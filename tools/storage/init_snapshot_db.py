"""Create a local SQLite baseline snapshot from a DataFrame, without overwriting.

No network, cache serving, or upsert. Only plain numeric and text types are accepted.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import numpy as np
import pandas as pd

_ROW = '__snapshot_row'
_INDEX = '__snapshot_index'
_TYPES = {'float64': 'REAL', 'int64': 'INTEGER', 'object': 'TEXT'}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _validate_series(series: pd.Series) -> str:
    dtype = str(series.dtype)
    if dtype not in _TYPES:
        raise ValueError('Unsupported dtype; no conversion performed')
    if dtype == 'object' and not all(x is None or isinstance(x, str) for x in series):
        raise ValueError('Unsupported object values; only strings and None accepted')
    return dtype


def _contract(frame: pd.DataFrame, lot_column: str | None, lot_index: bool) -> dict:
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        raise ValueError('Expected a nonempty DataFrame')
    if (lot_column is not None) == bool(lot_index):
        raise ValueError('Select exactly one LOT key source')
    if type(frame.columns) is not pd.Index or type(frame.index) not in (pd.Index, pd.RangeIndex):
        raise ValueError('Only ordinary columns and single-level Index/RangeIndex supported')
    labels = list(frame.columns)
    if not all(isinstance(x, str) and x and '\x00' not in x for x in labels):
        raise ValueError('Column labels must be nonempty strings')
    names = [x.casefold() for x in labels]
    if len(set(names)) != len(names) or set(names) & {_ROW, _INDEX}:
        raise ValueError('SQL column name collision')
    if not all(x is None or isinstance(x, str) for x in (frame.index.name, frame.columns.name)):
        raise ValueError('Unsupported axis name')
    index = pd.Series(frame.index, copy=False)
    index_dtype = _validate_series(index)
    if lot_index:
        key = index
    else:
        if lot_column not in labels:
            raise ValueError('Selected LOT column not found')
        key = frame[lot_column]
    if not all(isinstance(x, str) and x and x == x.strip() for x in key) or not key.is_unique:
        raise ValueError('LOT key must be unique, nonblank, unpadded text')
    return {
        'format_version': 1, 'state': 'BASELINE_ONLY', 'cache_enabled': False,
        'columns': labels, 'dtypes': [_validate_series(frame.iloc[:, i]) for i in range(len(labels))],
        'columns_name': frame.columns.name, 'columns_dtype': str(frame.columns.dtype), 'index_name': frame.index.name,
        'index_dtype': index_dtype, 'index_type': type(frame.index).__name__,
        'range_index': [frame.index.start, frame.index.stop, frame.index.step] if isinstance(frame.index, pd.RangeIndex) else None,
        'lot_key': _INDEX if lot_index else lot_column, 'lot_source': 'index' if lot_index else 'column',
        'rows': len(frame),
    }


def _sql_value(x):
    if isinstance(x, (float, np.floating)):
        return None if np.isnan(x) else float(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    return x


def _read_snapshot(connection: sqlite3.Connection) -> tuple[pd.DataFrame, dict]:
    meta = json.loads(connection.execute("SELECT value FROM metadata WHERE key='contract'").fetchone()[0])
    fields = [_INDEX, *meta['columns']]
    rows = connection.execute('SELECT ' + ','.join(map(_quote, fields)) + ' FROM final_features ORDER BY ' + _quote(_ROW)).fetchall()
    if len(rows) != meta['rows']:
        raise ValueError('Snapshot row count mismatch')
    columns = list(zip(*rows))
    index = pd.Index(columns[0], dtype=meta['index_dtype'], name=meta['index_name'])
    if meta['index_type'] == 'RangeIndex':
        expected = pd.RangeIndex(*meta['range_index'], name=meta['index_name'])
        pd.testing.assert_index_equal(index, pd.Index(expected.to_numpy(), name=expected.name), exact=True)
        index = expected
    restored = pd.DataFrame({i: pd.Series(values, dtype=dtype) for i, (values, dtype) in enumerate(zip(columns[1:], meta['dtypes'], strict=True))})
    restored.index = index
    restored.columns = pd.Index(meta['columns'], dtype=meta['columns_dtype'], name=meta['columns_name'])
    return restored, meta


def _compare(before: pd.DataFrame, after: pd.DataFrame) -> None:
    pd.testing.assert_frame_equal(before, after, check_exact=True, check_dtype=True, check_index_type=True, check_column_type=True)
    for a, b in [(pd.Series(before.index), pd.Series(after.index)), *((before.iloc[:, i], after.iloc[:, i]) for i in range(before.shape[1]))]:
        if str(a.dtype) == 'float64':
            x, y = a.to_numpy(), b.to_numpy()
            mask = x == 0.0
            if not np.array_equal(np.signbit(x[mask]), np.signbit(y[mask])):
                raise ValueError('Signed zero changed during roundtrip')


def create_snapshot(frame: pd.DataFrame, db_path: str | Path, *, lot_column: str | None = None, lot_index: bool = False) -> dict:
    """Publish a verified, owner-only new database. Existing paths are never replaced.

    The snapshot is explicitly not eligible for cache hits. The caller must choose
    a local, authorized destination; this function does not manage user permissions.
    """
    meta = _contract(frame, lot_column, lot_index)
    path = Path(db_path)
    if path.suffix != '.db':
        raise ValueError('Use a .db destination')
    if os.path.lexists(path):
        raise FileExistsError('Destination already exists; not overwritten')
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix='.snapshot-', suffix='.db', dir=path.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        with closing(sqlite3.connect(temp)) as db:
            with db:
                definitions = [f'{_quote(_ROW)} INTEGER PRIMARY KEY', f'{_quote(_INDEX)} {_TYPES[meta["index_dtype"]]}']
                definitions.extend(f'{_quote(c)} {_TYPES[d]}' for c, d in zip(meta['columns'], meta['dtypes'], strict=True))
                # Unique LOT key is non-null; explicit check makes SQLite NULL uniqueness irrelevant.
                definitions += [f'UNIQUE ({_quote(meta["lot_key"])})', f'CHECK ({_quote(meta["lot_key"])} IS NOT NULL)']
                db.execute('CREATE TABLE final_features (' + ','.join(definitions) + ') STRICT')
                db.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT')
                db.execute('INSERT INTO metadata VALUES (?, ?)', ('contract', json.dumps(meta, ensure_ascii=False, allow_nan=False)))
                db.executemany('INSERT INTO final_features VALUES (' + ','.join('?' for _ in range(len(meta['columns']) + 2)) + ')',
                               ((i, _sql_value(idx), *(_sql_value(x) for x in values)) for i, (idx, values) in enumerate(zip(frame.index, frame.itertuples(index=False, name=None), strict=True))))
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise RuntimeError('SQLite integrity check failed')
            if db.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() != 'wal':
                raise RuntimeError('WAL mode unavailable')
        # Reopen from disk, not from the original in-memory metadata.
        with closing(sqlite3.connect(temp)) as db:
            restored, persisted = _read_snapshot(db)
            _compare(frame, restored)
            if persisted != meta or db.execute('PRAGMA journal_mode').fetchone()[0].lower() != 'wal':
                raise RuntimeError('Persisted metadata or WAL verification failed')
        # No open connections or pending WAL sidecars when publishing the file.
        if any(Path(str(temp) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
            raise RuntimeError('Temporary database sidecars remain')
        # Same-filesystem exclusive publication; never replaces existing data.
        os.link(temp, path)
    finally:
        for suffix in ('', '-wal', '-shm', '-journal'):
            Path(str(temp) + suffix).unlink(missing_ok=True)
    return {'status': 'PASS', 'rows': len(frame), 'columns': frame.shape[1], 'journal_mode': 'wal',
            'metadata_persisted': True, 'roundtrip_exact': True, 'integrity_check': 'ok', 'cache_enabled': False}


def inspect_snapshot(db_path: str | Path) -> dict:
    """Read-only integrity and persisted contract check; no row values returned."""
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        integrity = db.execute('PRAGMA integrity_check').fetchall()
        restored, meta = _read_snapshot(db)
        actual = _contract(restored, meta['lot_key'] if meta['lot_source'] == 'column' else None,
                           meta['lot_source'] == 'index')
        wal = db.execute('PRAGMA journal_mode').fetchone()[0].lower()
        if integrity != [('ok',)] or meta != actual or wal != 'wal':
            raise RuntimeError('Snapshot integrity, contract, or WAL check failed')
        return {'status': 'PASS', 'rows': len(restored), 'columns': restored.shape[1],
                'journal_mode': wal, 'metadata_persisted': True, 'integrity_check': 'ok',
                'cache_enabled': False}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Inspect an existing baseline snapshot (read-only)')
    parser.add_argument('database')
    args = parser.parse_args()
    print(json.dumps(inspect_snapshot(args.database), ensure_ascii=False))
