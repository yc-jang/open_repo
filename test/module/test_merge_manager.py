from dataclasses import replace
from pathlib import Path
import sqlite3
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from source.module.merge_manager import (MergeManager, ProductRule, RequestApproval,
                                        RequestContext, resolve_product)
from source.storage.merged_store import MergedStore


RULES = (ProductRule('X-01', False, 'example_a'),
         ProductRule('X-01', True, 'example_b'),
         ProductRule('X-', False, 'example_a', 'contains'),
         ProductRule('Y-', False, 'example_y', 'contains'))
APPROVAL = RequestApproval(True, True, True, True, True, True)


def frame(lots=('A', 'B'), values=(1., 2.)):
    return pd.DataFrame({'key': list(lots), 'value': list(values),
                         'integer': [2**60+i for i in range(len(lots))]})


def valid(f):
    return isinstance(f, pd.DataFrame) and not f.empty and f['key'].is_unique


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / 'cache'
    root.mkdir()
    inp = tmp_path / 'sample.csv'
    inp.write_text('synthetic input\n')
    context = RequestContext('X-01', False, {'input': inp}, 'build-1', 'schema-1',
                             'scope-1', 'actual', {'condition': 1}, True)
    m = MergeManager(root, RULES, lot_column='key')
    return m, context, inp


def execute(m, c, f=frame, **kwargs):
    return m.execute(f, lambda: c, **kwargs)


def requested(m, c, f=frame, **kwargs):
    return execute(m, c, f, mode='request', approval=APPROVAL, validate_result=valid, **kwargs)


def test_exact_rules_override_family():
    assert resolve_product('X-01', False, RULES, allow_family=True).exact
    assert resolve_product('X-01', True, RULES).product == 'example_b'
    assert resolve_product('X-99', False, RULES, allow_family=True).product == 'example_a'
    with pytest.raises(ValueError):
        resolve_product('X-99', False, RULES)


def test_ambiguous_unknown_unsafe_rules():
    with pytest.raises(ValueError):
        resolve_product('X-Y-', False, RULES, allow_family=True)
    with pytest.raises(ValueError):
        resolve_product('X-01', False, [ProductRule('X-01', False, '../escape')])
    with pytest.raises(ValueError):
        resolve_product('Z', False, RULES, allow_family=True)
    with pytest.raises(ValueError):
        resolve_product('X-01', False, RULES + (RULES[0],))


def test_off_never_touches_context_or_db(setup):
    m, c, _ = setup
    f = frame()
    def forbidden():
        pytest.fail('context must not run')
    r = m.execute(lambda: f, forbidden)
    assert r.status == 'OFF' and r.frame is f and not list(m.root.iterdir())


def test_shadow_always_calculates_and_returns_original(setup):
    m, c, _ = setup
    f = frame()
    calls = []
    def calc():
        calls.append(1)
        return f
    for _ in range(2):
        r = execute(m, c, calc, mode='shadow')
        assert r.status == 'SHADOW_SAVED' and r.frame is f
    assert len(calls) == 2
    assert (m.root/'shadow'/'example_a.db').is_file()
    assert not (m.root/'request').exists()


def test_shadow_never_promotes_to_hit(setup):
    m, c, _ = setup
    assert execute(m, c, mode='shadow').status == 'SHADOW_SAVED'
    f = frame(values=(8., 9.))
    assert requested(m, c, lambda: f).status == 'MISS_SAVED'
    r = requested(m, c, lambda: pytest.fail('expected hit'))
    assert r.status == 'REQUEST_HIT'
    pd.testing.assert_frame_equal(r.frame, f, check_exact=True)


def test_gate_requires_all_approval_and_validator(setup):
    m, c, _ = setup
    for a, v in [(None, valid), (RequestApproval(), valid), (APPROVAL, None),
                 (replace(APPROVAL, side_effects_safe=False), valid)]:
        r = execute(m, c, mode='request', approval=a, validate_result=v)
        assert (r.status, r.reason) == ('BYPASS', 'request_not_approved')
    assert not list(m.root.iterdir())


def test_family_only_shadow_and_full_code_isolated(setup):
    m, c, _ = setup
    c1 = replace(c, product_code='X-02')
    c2 = replace(c, product_code='X-03')
    assert execute(m, c1, mode='shadow').status == 'SHADOW_SAVED'
    assert execute(m, c2, lambda: frame(values=(3.,4.)), mode='shadow').status == 'SHADOW_SAVED'
    assert execute(m, c1, mode='shadow').status == 'SHADOW_SAVED'
    assert requested(m, c1).status == 'BYPASS'


def test_unknown_and_unauthorized_bypass(setup):
    m, c, _ = setup
    for ctx in (replace(c, product_code='unknown'), replace(c, access_verified=False)):
        f = frame()
        r = execute(m, ctx, lambda: f, mode='shadow')
        assert r.status == 'BYPASS' and r.frame is f
    assert not list(m.root.iterdir())


def test_request_exact_hit_and_changed_bytes_miss(setup):
    m, c, inp = setup
    assert requested(m, c).status == 'MISS_SAVED'
    assert requested(m, c, lambda: pytest.fail('unexpected compute')).status == 'REQUEST_HIT'
    inp.write_text('different synthetic input\n')
    assert requested(m, c, lambda: frame(values=(9.,10.))).status == 'MISS_SAVED'


@pytest.mark.parametrize('change', [dict(options={'condition':2}), dict(calculation_version='build-2'),
    dict(schema_version='schema-2'), dict(access_scope='scope-2'), dict(source_mode='scenario'),
    dict(variant=True)])
def test_identity_isolation(setup, change):
    m, c, _ = setup
    assert requested(m, c).status == 'MISS_SAVED'
    changed = replace(c, **change)
    assert requested(m, changed, lambda: frame(values=(5.,6.))).status == 'MISS_SAVED'
    assert requested(m, c, lambda: pytest.fail('unexpected compute')).status == 'REQUEST_HIT'


def test_overlap_invalidates_older_request_and_outside_rows_remain(setup):
    m, c, inp = setup
    assert requested(m, c).status == 'MISS_SAVED'
    other = inp.with_name('other.csv')
    other.write_text('second request')
    c2 = replace(c, files={'input':other})
    assert requested(m, c2, lambda: frame(('B','C'), (20.,30.))).status == 'MISS_SAVED'
    with sqlite3.connect(m.root/'request'/'example_a.db') as db:
        assert db.execute('SELECT count(*) FROM final_features').fetchone()[0] == 3
    assert requested(m, c).status == 'MISS_SAVED'


def test_shadow_divergence_does_not_replace_prior(setup):
    m, c, _ = setup
    assert execute(m, c, mode='shadow').status == 'SHADOW_SAVED'
    f = frame(values=(8.,9.))
    r = execute(m, c, lambda: f, mode='shadow')
    assert r.status == 'SHADOW_DIVERGENCE' and r.frame is f
    assert execute(m, c, mode='shadow').status == 'SHADOW_SAVED'


def test_input_changed_during_calculation_skips_save(setup):
    m, c, inp = setup
    def calc():
        inp.write_text('changed while calculating')
        return frame()
    r = execute(m, c, calc, mode='shadow')
    assert r.reason == 'input_changed_during_calculation' and not list(m.root.iterdir())


def test_context_changed_before_hit_falls_back(setup):
    m, c, inp = setup
    assert requested(m, c).status == 'MISS_SAVED'
    def validate(f):
        inp.write_text('changed while checking cached result')
        return True
    r = m.execute(frame, lambda: c, mode='request', approval=APPROVAL, validate_result=validate)
    assert r.status == 'BYPASS' and r.reason == 'input_changed_before_hit'


def test_business_exception_propagates_without_save(setup):
    m, c, _ = setup
    calls = []
    def calc():
        calls.append(1)
        raise RuntimeError('synthetic business failure')
    with pytest.raises(RuntimeError, match='synthetic business failure'):
        execute(m, c, calc, mode='shadow')
    assert len(calls) == 1 and not list(m.root.iterdir())


def test_bad_file_map_bypasses_without_exposing_details(setup):
    m, c, inp = setup
    r = execute(m, replace(c, files={'input': inp.with_name('missing.csv')}), mode='shadow')
    assert r.status == 'BYPASS' and r.reason == 'lookup_FileNotFoundError'
    assert 'missing' not in r.reason
    assert not list(m.root.iterdir())


@pytest.mark.parametrize('invalid', ['attrs','empty','duplicate','schema'])
def test_unsupported_result_preserved_not_cached(setup, invalid):
    m, c, _ = setup
    if invalid == 'schema':
        assert execute(m, c, mode='shadow').status == 'SHADOW_SAVED'
        f = frame().assign(other=1)
        # new input key; ensure schema change reaches save rather than divergence check.
        c = replace(c, options={'condition':2})
    elif invalid == 'attrs':
        f = frame(); f.attrs['basis'] = {'synthetic':1}
    elif invalid == 'empty':
        f = frame().iloc[:0]
    else:
        f = frame(('A','A'))
    r = execute(m, c, lambda: f, mode='shadow')
    assert r.status == 'BYPASS' and r.frame is f


def test_result_validation_prevents_write_and_hit(setup):
    m, c, _ = setup
    assert execute(m, c, mode='shadow', validate_result=lambda f: False).reason == 'result_rejected'
    assert not list(m.root.iterdir())
    assert requested(m, c).status == 'MISS_SAVED'
    r = m.execute(frame, lambda: c, mode='request', approval=APPROVAL, validate_result=lambda f: False)
    assert r.status == 'BYPASS' and r.reason == 'cached_result_rejected'


def test_corrupt_or_baseline_file_not_changed(setup):
    m, c, _ = setup
    p = m.root/'shadow'/'example_a.db'
    p.parent.mkdir()
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE baseline (id INTEGER)')
        db.execute('INSERT INTO baseline VALUES (5)')
    original = p.read_bytes()
    r = execute(m, c, mode='shadow')
    assert r.status == 'BYPASS' and p.read_bytes() == original


def test_store_symlink_is_rejected(setup):
    m, c, inp = setup
    target = inp.with_name('baseline.db')
    target.write_bytes(b'synthetic baseline')
    p = m.root/'shadow'/'example_a.db'
    p.parent.mkdir()
    p.symlink_to(target)
    assert execute(m, c, mode='shadow').status == 'BYPASS'
    assert target.read_bytes() == b'synthetic baseline'


def test_write_error_returns_exact_original(setup, monkeypatch):
    m, c, _ = setup
    f = frame()
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('synthetic failure')
    monkeypatch.setattr(MergedStore, 'save', fail)
    r = execute(m, c, lambda: f, mode='shadow')
    assert r.status == 'BYPASS' and r.reason == 'save_OperationalError' and r.frame is f
    # No valid request record, so even later shadow runs calculate again.
    with sqlite3.connect(m.root/'shadow'/'example_a.db') as db:
        assert db.execute('SELECT count(*) FROM cache_requests').fetchone()[0] == 0


def test_index_lot_contract(setup):
    m, c, _ = setup
    m = MergeManager(m.root, RULES, lot_index=True)
    f = frame().set_index('key')
    r = m.execute(lambda: f, lambda: c, mode='request', approval=APPROVAL, validate_result=lambda x: x.index.is_unique)
    assert r.status == 'MISS_SAVED'
    r = m.execute(lambda: pytest.fail('unexpected compute'), lambda: c, mode='request', approval=APPROVAL, validate_result=lambda x: x.index.is_unique)
    assert r.status == 'REQUEST_HIT'
    pd.testing.assert_frame_equal(f, r.frame, check_exact=True)


def test_lot_key_contract_change_cannot_hit(setup):
    m, c, _ = setup
    f = frame().assign(alternate=['Z','W'])
    assert requested(m, c, lambda: f).status == 'MISS_SAVED'
    changed = MergeManager(m.root, RULES, lot_column='alternate')
    r = requested(changed, c, lambda: f)
    assert r.status == 'BYPASS' and r.frame is f


def test_missing_input_after_validation_does_not_save(setup):
    m, c, inp = setup
    def validate(f):
        inp.write_text('changed while validating')
        return True
    r = execute(m, c, mode='shadow', validate_result=validate)
    assert r.status == 'BYPASS' and not list(m.root.iterdir())
