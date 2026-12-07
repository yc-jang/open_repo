"""Generic local request-snapshot store. No automatic cache activation or business imports."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import uuid

import numpy as np
import pandas as pd

_ROW = '__cache_position'
_INDEX = '__cache_index'
_NS = '__cache_namespace'
_LOT = '__cache_lot'
_REV = '__cache_revision'
_TYPES = {'float64': 'REAL', 'int64': 'INTEGER', 'object': 'TEXT'}
_APP_ID = 0x4D535431
_FORMAT = 1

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


def _compare(before: pd.DataFrame, after: pd.DataFrame) -> None:
    pd.testing.assert_frame_equal(before, after, check_exact=True, check_dtype=True, check_index_type=True, check_column_type=True)
    for a, b in [(pd.Series(before.index), pd.Series(after.index)), *((before.iloc[:, i], after.iloc[:, i]) for i in range(before.shape[1]))]:
        if str(a.dtype) == 'float64':
            x, y = a.to_numpy(), b.to_numpy()
            mask = x == 0.0
            if not np.array_equal(np.signbit(x[mask]), np.signbit(y[mask])):
                raise ValueError('Signed zero changed during roundtrip')



def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _validate_options(value):
    if value is None or type(value) in (bool, int, str):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            _validate_options(item)
        return
    if type(value) is dict and all(type(k) is str for k in value):
        for item in value.values():
            _validate_options(item)
        return
    raise ValueError('Options must be explicitly normalized JSON values')


def _digest(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class RequestKey:
    namespace: str
    signature: str

    def __post_init__(self):
        for v in (self.namespace, self.signature):
            if not isinstance(v, str) or len(v) != 64 or any(c not in '0123456789abcdef' for c in v):
                raise ValueError('Expected SHA256 keys')


def _file_digest(path: Path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('Not a regular file')
    with path.open('rb') as f:
        a = os.fstat(f.fileno())
        if not stat.S_ISREG(a.st_mode):
            raise ValueError('Not a regular file')
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
        b = os.fstat(f.fileno())
    c = path.stat()
    def identity(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    if identity(a) != identity(b) or identity(b) != identity(c):
        raise ValueError('Input changed while fingerprinting')
    return h.hexdigest()


def request_key(files: dict, *, product: str, calculation_version: str,
                schema_version: str, access_scope: str, source_mode: str,
                options: dict, input_root: str | Path | None = None) -> RequestKey:
    """Conservative exact-request identity. Caller must include ALL dependencies.

    Input map order, list order, file paths, file bytes and explicit absent values
    are significant. Absolute paths are default; relative identities are allowed
    only with an explicitly verified root and path-independent calculation contract.
    Authorization and immutable completed input bundles are caller responsibilities.
    """
    fields = (product, calculation_version, schema_version, access_scope, source_mode)
    if not all(isinstance(x, str) and x.strip() for x in fields):
        raise ValueError('Explicit nonempty identity fields required')
    if not isinstance(files, dict) or not files or not isinstance(options, dict):
        raise ValueError('Expected file and option mappings')
    _validate_options(options)
    root = Path(input_root).resolve(strict=True) if input_root is not None else None
    def one(value):
        if value is None:
            return None
        if not isinstance(value, (str, os.PathLike)) or not str(value):
            raise ValueError('Unsupported file mapping value')
        original = Path(value).absolute()
        p = original.resolve(strict=True)
        if root is not None:
            p.relative_to(root)  # reject links outside the approved input root
            label = original.relative_to(root).as_posix()
        else:
            label = str(original)
        return [label, _file_digest(p)]
    entries = []
    present = 0
    for role, value in files.items():
        if not isinstance(role, str) or not role:
            raise ValueError('Expected explicit string file role')
        if isinstance(value, (list, tuple)):
            paths = [one(p) for p in value]
            present += sum(p is not None for p in paths)
            entries.append([role, type(value).__name__, paths])
        else:
            item = one(value)
            present += item is not None
            entries.append([role, 'single', item])
    if not present:
        raise ValueError('No input files supplied')
    ns = _digest([_FORMAT, *fields, options])
    return RequestKey(ns, _digest([ns, entries]))


def _frame_meta(frame, lot_column, lot_index):
    if not isinstance(frame, pd.DataFrame) or frame.attrs or not frame.flags.allows_duplicate_labels:
        raise ValueError('Unsupported frame or attrs/flags; no lossy cache storage')
    meta = _contract(frame, lot_column, lot_index)
    if {c.casefold() for c in meta['columns']} & {_NS, _LOT, _REV}:
        raise ValueError('Reserved cache column collision')
    # Do not mark a regular cache store as the old snapshot format.
    for k in ('format_version', 'state', 'cache_enabled'):
        del meta[k]
    return meta


def _schema(meta):
    return {k: v for k, v in meta.items() if k not in ('rows', 'range_index', 'index_type')}


def _restore(rows, meta):
    if len(rows) != meta['rows'] or not rows:
        raise ValueError('Incomplete request result')
    data = list(zip(*rows))
    index = pd.Index(data[0], dtype=meta['index_dtype'], name=meta['index_name'])
    if meta['index_type'] == 'RangeIndex':
        expected = pd.RangeIndex(*meta['range_index'], name=meta['index_name'])
        pd.testing.assert_index_equal(index, pd.Index(expected.to_numpy(), name=expected.name), exact=True)
        index = expected
    elif meta['index_type'] != 'Index':
        raise ValueError('Unsupported index type')
    restored = pd.DataFrame({i: pd.Series(values, dtype=dtype) for i, (values, dtype) in enumerate(zip(data[1:], meta['dtypes'], strict=True))})
    restored.index = index
    restored.columns = pd.Index(meta['columns'], dtype=meta['columns_dtype'], name=meta['columns_name'])
    return restored


class MergedStore:
    """One new store per product/schema. Never opens a baseline DB as a store.

    `load` is a low-level exact-request lookup, not permission to bypass MergeAll.
    Integrating caller must keep hits disabled until actual contracts are verified.
    """
    def __init__(self, path: str | Path):
        self.path = Path(path)
        with closing(self._connect(readonly=True)) as db:
            self.schema = self._read_schema(db)

    @classmethod
    def create(cls, path, example, *, lot_column=None, lot_index=False):
        meta = _frame_meta(example, lot_column, lot_index)
        schema = _schema(meta)
        path = Path(path)
        if path.suffix != '.db' or os.path.lexists(path):
            raise FileExistsError('New .db path required; never overwrite')
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temp_name = tempfile.mkstemp(prefix='.store-', suffix='.db', dir=path.parent)
        os.close(fd)
        temp = Path(temp_name)
        try:
            with closing(sqlite3.connect(temp)) as db:
                with db:
                    db.execute(f'PRAGMA application_id={_APP_ID}')
                    db.execute(f'PRAGMA user_version={_FORMAT}')
                    db.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT')
                    db.execute('INSERT INTO metadata VALUES (?,?)', ('schema', _json(schema)))
                    defs = [f'{_quote(c)} TEXT NOT NULL' for c in (_NS, _LOT, _REV)]
                    defs.append(f'{_quote(_INDEX)} {_TYPES[meta["index_dtype"]]}')
                    defs.extend(f'{_quote(c)} {_TYPES[d]}' for c, d in zip(meta['columns'], meta['dtypes'], strict=True))
                    defs.append(f'PRIMARY KEY ({_quote(_NS)}, {_quote(_LOT)})')
                    db.execute('CREATE TABLE final_features (' + ','.join(defs) + ') STRICT')
                    db.execute('CREATE TABLE cache_requests (signature TEXT PRIMARY KEY, namespace TEXT NOT NULL, revision TEXT NOT NULL, frame_meta TEXT NOT NULL) STRICT')
                    db.execute('CREATE TABLE request_members (signature TEXT NOT NULL REFERENCES cache_requests(signature) ON DELETE CASCADE, position INTEGER NOT NULL, lot TEXT NOT NULL, PRIMARY KEY(signature,position), UNIQUE(signature,lot)) STRICT')
                if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                    raise RuntimeError('WAL required')
                if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise RuntimeError('Integrity check failed')
            if any(Path(str(temp) + s).exists() for s in ('-wal', '-shm', '-journal')):
                raise RuntimeError('Unexpected SQLite sidecar during creation')
            os.link(temp, path)
        finally:
            for suffix in ('', '-wal', '-shm', '-journal'):
                Path(str(temp) + suffix).unlink(missing_ok=True)
        return cls(path)

    def _connect(self, *, readonly=False):
        uri = self.path.resolve().as_uri() + ('?mode=ro' if readonly else '?mode=rw')
        db = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            if db.execute('PRAGMA application_id').fetchone()[0] != _APP_ID or db.execute('PRAGMA user_version').fetchone()[0] != _FORMAT:
                raise ValueError('Not a compatible merged store')
            if db.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                raise ValueError('WAL required')
            db.execute('PRAGMA foreign_keys=ON')
            return db
        except BaseException:
            db.close()
            raise

    @staticmethod
    def _read_schema(db):
        return json.loads(db.execute("SELECT value FROM metadata WHERE key='schema'").fetchone()[0])

    def _load_in(self, db, key):
        record = db.execute('SELECT namespace,revision,frame_meta FROM cache_requests WHERE signature=?', (key.signature,)).fetchone()
        if record is None or record[0] != key.namespace:
            return None
        ns, rev, raw_meta = record
        meta = json.loads(raw_meta)
        if _schema(meta) != self.schema:
            raise ValueError('Stored request schema mismatch')
        fields = ','.join('f.' + _quote(c) for c in [_INDEX, *meta['columns']])
        query = f'''SELECT m.position, m.lot, {fields} FROM request_members m
                    JOIN final_features f ON f.{_quote(_LOT)}=m.lot
                    AND f.{_quote(_NS)}=? AND f.{_quote(_REV)}=?
                    WHERE m.signature=? ORDER BY m.position'''
        rows = db.execute(query, (ns, rev, key.signature)).fetchall()
        if len(rows) != meta['rows'] or [r[0] for r in rows] != list(range(meta['rows'])):
            return None  # overlap was overwritten; no mixed-generation result
        frame = _restore([r[2:] for r in rows], meta)
        column = None if meta['lot_source'] == 'index' else meta['lot_key']
        actual_meta = _frame_meta(frame, column, meta['lot_source'] == 'index')
        lots = list(frame.index if column is None else frame[column])
        if actual_meta != meta or lots != [r[1] for r in rows]:
            raise ValueError('Stored result contract mismatch')
        return frame

    def load(self, key: RequestKey):
        with closing(self._connect(readonly=True)) as db:
            db.execute('BEGIN')
            return self._load_in(db, key)

    def save(self, key: RequestKey, frame: pd.DataFrame, *, lot_column=None, lot_index=False):
        """Atomic full-result UPSERT. Existing other namespaces/LOTS are untouched."""
        meta = _frame_meta(frame, lot_column, lot_index)
        if _schema(meta) != self.schema:
            raise ValueError('Schema changed; do not overwrite')
        lots = list(frame.index if lot_index else frame[lot_column])
        revision = uuid.uuid4().hex
        fields = [_NS, _LOT, _REV, _INDEX, *meta['columns']]
        sql = ('INSERT INTO final_features (' + ','.join(map(_quote, fields)) + ') VALUES (' + ','.join('?' for _ in fields) + ') '
               f'ON CONFLICT({_quote(_NS)}, {_quote(_LOT)}) DO UPDATE SET ' + ','.join(f'{_quote(c)}=excluded.{_quote(c)}' for c in fields[2:]))
        # Prepare rows before acquiring the write lock.
        rows = [(key.namespace, lot, revision, _sql_value(idx), *(_sql_value(x) for x in values))
                for lot, idx, values in zip(lots, frame.index, frame.itertuples(index=False, name=None), strict=True)]
        with closing(self._connect()) as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if self._read_schema(db) != self.schema:
                    raise ValueError('Store schema changed')
                db.execute('DELETE FROM cache_requests WHERE signature=?', (key.signature,))
                db.executemany(sql, rows)
                db.execute('INSERT INTO cache_requests VALUES (?,?,?,?)', (key.signature, key.namespace, revision, _json(meta)))
                db.executemany('INSERT INTO request_members VALUES (?,?,?)', ((key.signature, i, lot) for i, lot in enumerate(lots)))
                restored = self._load_in(db, key)
                if restored is None:
                    raise RuntimeError('Stored request not complete')
                _compare(frame, restored)
        return {'status': 'PASS', 'rows': len(frame), 'columns': frame.shape[1], 'roundtrip_exact': True}
