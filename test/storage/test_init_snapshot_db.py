from pathlib import Path
import runpy
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

create = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'tools/storage/init_snapshot_db.py'))['create_snapshot']


def frame():
    f = pd.DataFrame({f'x{i}': [0.1, np.nan, 2.5] for i in range(112)})
    f.insert(0, 'lot "key"', pd.Series(['001', '002', '003'], dtype=object))
    f['count'] = [2**63-1, -2**63, 1]
    return f


def test_wide_persisted(tmp_path):
    path = tmp_path / 'sample.db'
    result = create(frame(), path, lot_column='lot "key"')
    assert result['status'] == 'PASS' and result['columns'] == 114
    assert result['metadata_persisted'] and not result['cache_enabled']
    assert path.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA journal_mode').fetchone() == ('wal',)
        assert db.execute('SELECT count(*) FROM final_features').fetchone() == (3,)
        assert db.execute('SELECT count FROM final_features ORDER BY __snapshot_row').fetchall()[0] == (2**63-1,)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute('INSERT INTO final_features SELECT 99, __snapshot_index, ' + ','.join('"'+x.replace('"','""')+'"' for x in frame().columns) + ' FROM final_features LIMIT 1')


def test_index_key(tmp_path):
    f = frame().set_index('lot "key"')
    assert create(f, tmp_path/'i.db', lot_index=True)['roundtrip_exact']


def test_no_overwrite(tmp_path):
    path = tmp_path/'x.db'
    path.write_bytes(b'original')
    with pytest.raises(FileExistsError):
        create(frame(), path, lot_column='lot "key"')
    assert path.read_bytes() == b'original'


@pytest.mark.parametrize('kind', ['duplicate', 'blank', 'dtype', 'collision', 'empty', 'signed_zero'])
def test_reject(tmp_path, kind):
    f = frame()
    if kind == 'duplicate': f.iloc[1, 0] = '001'
    elif kind == 'blank': f.iloc[1, 0] = ' '
    elif kind == 'dtype': f['x0'] = pd.date_range('2020-01-01', periods=3)
    elif kind == 'collision': f['X0'] = 1
    elif kind == 'empty': f = f.iloc[:0]
    else: f.iloc[0, 1] = -0.0
    path = tmp_path/'x.db'
    with pytest.raises((ValueError, AssertionError)):
        create(f, path, lot_column='lot "key"')
    assert not path.exists()
    assert not list(tmp_path.glob('.snapshot-*'))


def test_read_only_inspection(tmp_path):
    inspect = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'tools/storage/init_snapshot_db.py'))['inspect_snapshot']
    path = tmp_path/'read.db'
    with pytest.raises(sqlite3.OperationalError):
        inspect(path)
    assert not path.exists()
    create(frame(), path, lot_column='lot "key"')
    result = inspect(path)
    assert result['status'] == 'PASS' and result['rows'] == 3 and result['columns'] == 114
