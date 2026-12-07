from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import sqlite3
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from source.storage.merged_store import MergedStore, RequestKey, request_key


def key(label, scope='a'):
    h = lambda x: hashlib.sha256(x.encode()).hexdigest()
    return RequestKey(h(scope), h(scope + ':' + label))


def frame(lots=('A','B'), values=(1.,2.)):
    return pd.DataFrame({'lot': list(lots), 'f': list(values), 'integer': [2**60 + i for i in range(len(lots))], 'text': [None]*len(lots)})


@pytest.fixture
def store(tmp_path):
    return MergedStore.create(tmp_path/'store.db', frame(), lot_column='lot')


def test_exact_roundtrip(store):
    f = frame(('B','A'), (np.nan, 1.25))
    f.index = pd.RangeIndex(10, 14, 2, name='row')
    # Index name is schema; create with matching example instead of coercing.
    s = MergedStore.create(store.path.parent/'named.db', f, lot_column='lot')
    assert s.save(key('a'), f, lot_column='lot')['roundtrip_exact']
    pd.testing.assert_frame_equal(MergedStore(s.path).load(key('a')), f, check_exact=True)


def test_overlapping_full_upsert(store):
    a, b, c = key('first'), key('second'), key('unrelated')
    store.save(a, frame(), lot_column='lot')
    f = frame(('X','Y'), (7.,8.))
    store.save(c, f, lot_column='lot')
    new = frame(('B','C'), (20.,30.))
    store.save(b, new, lot_column='lot')
    assert store.load(a) is None
    pd.testing.assert_frame_equal(store.load(b), new, check_exact=True)
    pd.testing.assert_frame_equal(store.load(c), f, check_exact=True)
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT count(*) FROM final_features').fetchone()[0] == 5
        assert db.execute('SELECT f FROM final_features WHERE lot=?', ('A',)).fetchone()[0] == 1.


def test_namespace_isolation(store):
    f = frame()
    store.save(key('a','one'), f, lot_column='lot')
    store.save(key('a','two'), frame(values=(4.,5.)), lot_column='lot')
    pd.testing.assert_frame_equal(store.load(key('a','one')), f)
    assert store.load(RequestKey(key('a','two').namespace, key('a','one').signature)) is None


def test_same_request_replaced(store):
    k = key('a')
    store.save(k, frame(), lot_column='lot')
    f = frame(('C','B'),(5.,6.))
    store.save(k, f, lot_column='lot')
    pd.testing.assert_frame_equal(store.load(k), f)


def test_schema_and_attrs_rejected(store):
    k = key('a')
    old = frame()
    store.save(k, old, lot_column='lot')
    for f in [old.rename(columns={'f':'new'}), old.assign(f=[1,2]), old.iloc[:0], frame(('A','A')), frame(('A',' '))]:
        with pytest.raises(ValueError):
            store.save(k, f, lot_column='lot')
    bad = old.copy()
    bad.attrs['example'] = {'x': 1}
    with pytest.raises(ValueError):
        store.save(k, bad, lot_column='lot')
    pd.testing.assert_frame_equal(store.load(k), old)


def test_transaction_rollback_on_late_failure(store, monkeypatch):
    import source.storage.merged_store as module
    old = frame()
    store.save(key('a'), old, lot_column='lot')
    def fail(*a):
        raise ValueError('synthetic failure after write')
    with monkeypatch.context() as m:
        m.setattr(module, '_compare', fail)
        with pytest.raises(ValueError):
            store.save(key('b'), frame(values=(4.,5.)), lot_column='lot')
    pd.testing.assert_frame_equal(store.load(key('a')), old)
    assert store.load(key('b')) is None


def test_index_key_and_reordering(tmp_path):
    f = frame().set_index('lot')
    s = MergedStore.create(tmp_path/'indexed.db', f, lot_index=True)
    s.save(key('a'), f.iloc[::-1], lot_index=True)
    pd.testing.assert_frame_equal(s.load(key('a')), f.iloc[::-1])


def test_existing_db_not_touched(tmp_path):
    p = tmp_path/'old.db'
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE example (value TEXT)')
    before = p.read_bytes()
    with pytest.raises(FileExistsError):
        MergedStore.create(p, frame(), lot_column='lot')
    with pytest.raises(ValueError):
        MergedStore(p)
    assert p.read_bytes() == before


def test_fingerprint_content_and_scope(tmp_path):
    p = tmp_path/'a.csv'
    q = tmp_path/'b.csv'
    p.write_text('one'); q.write_text('two')
    args = dict(product='test', calculation_version='test-code', schema_version='1', access_scope='test-scope', source_mode='test', options={'flag':False})
    k = request_key({'one':p,'two':[q]}, **args)
    assert request_key({'one':p,'two':[q]}, **args) == k
    assert request_key({'two':[q],'one':p}, **args) != k
    assert request_key({'one':p,'two':[q]}, **(args|{'options':{'flag':True}})) != k
    assert request_key({'one':p,'two':[q]}, **(args|{'access_scope':'other'})) != k
    p.write_text('new')
    assert request_key({'one':p,'two':[q]}, **args) != k
    with pytest.raises(FileNotFoundError):
        request_key({'one':tmp_path/'missing'}, **args)
    with pytest.raises(ValueError):
        request_key({'one':None}, **args)


def test_relative_path_requires_verified_root(tmp_path):
    roots = [tmp_path/'r1',tmp_path/'r2']
    for r in roots:
        r.mkdir(); (r/'a.csv').write_text('same')
    args = dict(product='test', calculation_version='test-code', schema_version='1', access_scope='test-scope', source_mode='test', options={})
    assert request_key({'r':roots[0]/'a.csv'}, **args) != request_key({'r':roots[1]/'a.csv'}, **args)
    assert request_key({'r':roots[0]/'a.csv'}, input_root=roots[0], **args) == request_key({'r':roots[1]/'a.csv'}, input_root=roots[1], **args)
    with pytest.raises(ValueError):
        request_key({'r':roots[1]/'a.csv'}, input_root=roots[0], **args)


def test_concurrent_disjoint_writes(store):
    def run(i):
        f = frame((f'A{i}',f'B{i}'),(float(i),float(i+1)))
        k = key(str(i))
        s = MergedStore(store.path)
        s.save(k,f,lot_column='lot')
        return k,f
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(run, range(10)))
    for k,f in results:
        pd.testing.assert_frame_equal(store.load(k),f,check_exact=True)
    with sqlite3.connect(store.path) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_signed_zero_no_silent_loss(store):
    f = frame(values=(-0.,1.))
    try:
        store.save(key('zero'),f,lot_column='lot')
    except ValueError as e:
        assert 'Signed zero' in str(e)
        assert store.load(key('zero')) is None
    else:
        assert np.signbit(store.load(key('zero')).f.iloc[0])


def test_options_types_and_file_order(tmp_path):
    p,q = tmp_path/'a.csv',tmp_path/'b.csv'
    p.write_text('a'); q.write_text('b')
    args = dict(product='test', calculation_version='v1', schema_version='1', access_scope='local', source_mode='actual', options={'v':1})
    assert request_key({'r':[p,q]}, **args) != request_key({'r':[q,p]}, **args)
    assert request_key({'r':[p,q]}, **args) != request_key({'r':[p,q]}, **(args|{'options':{'v':'1'}}))
    for bad in ({1:'x'}, {'v':(1,2)}, {'v':float('nan')}):
        with pytest.raises(ValueError):
            request_key({'r':[p,q]}, **(args|{'options':bad}))


def test_concurrent_overlap_no_mixed_request(store):
    def run(i):
        f = frame(('A','B'), (float(i),float(i+100)))
        k = key(str(i))
        MergedStore(store.path).save(k,f,lot_column='lot')
        return k,f
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(run, range(10)))
    hits = 0
    for k,f in results:
        actual = store.load(k)
        if actual is not None:
            hits += 1
            pd.testing.assert_frame_equal(actual,f,check_exact=True)
    assert hits == 1
