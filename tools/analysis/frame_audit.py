"""Local-only DataFrame diagnostics; no network or production database writes."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

import numpy as np
import pandas as pd


def _supported(series: pd.Series) -> bool:
    dtype = series.dtype
    if str(dtype) in {"int64", "float64", "bool"}:
        return True
    if isinstance(dtype, pd.StringDtype):
        return True
    if pd.api.types.is_object_dtype(dtype):
        # Preserve None as None; do not conflate other missing-value types.
        return all(value is None or isinstance(value, str) for value in series)
    return False


def _key_stats(key: pd.Series) -> dict:
    missing = key.isna()
    blank = pd.Series([isinstance(x, str) and not x.strip() for x in key],
                      index=key.index, dtype=bool)
    padded = pd.Series([isinstance(x, str) and x != x.strip() for x in key],
                       index=key.index, dtype=bool)
    valid = key.loc[~(missing | blank)]
    non_text = sum(not isinstance(x, str) for x in valid)
    try:
        duplicate = int(valid.duplicated(keep=False).sum())
    except TypeError:
        duplicate = None
    null_count = int(missing.sum())
    blank_count = int(blank.sum())
    padded_count = int(padded.sum())
    if len(key) == 0 or null_count or blank_count or duplicate:
        status = "FAIL"
    elif duplicate is None or non_text or padded_count:
        status = "REVIEWED"
    else:
        status = "PASS"
    return {"status": status, "null_rows": null_count, "blank_rows": blank_count,
            "duplicate_rows": duplicate, "padded_rows": padded_count,
            "non_text_rows": non_text}


def audit_frame(frame: pd.DataFrame, *, lot_column=None, lot_position=None,
                lot_index=False, report_dir=None, label=None) -> dict:
    """Return aggregate diagnostics. Optional local report contains schema labels, not row values.

    Select the key by one exact column label, zero-based position, or single-level index.
    No key is guessed. No normalization or frame mutation is performed.
    """
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("Expected a pandas DataFrame")
    if sum((lot_column is not None, lot_position is not None, bool(lot_index))) > 1:
        raise ValueError("Select only one key source")
    key = None
    key_source = "not_selected"
    if lot_column is not None:
        key = frame[lot_column]
        if not isinstance(key, pd.Series):
            raise ValueError("Selected label does not identify one column")
        key_source = "column"
    elif lot_position is not None:
        if not isinstance(lot_position, int) or not 0 <= lot_position < frame.shape[1]:
            raise ValueError("Invalid zero-based key position")
        key = frame.iloc[:, lot_position]
        key_source = "column_position"
    elif lot_index:
        if isinstance(frame.index, pd.MultiIndex):
            raise ValueError("Select a single-level index or explicit column")
        key = pd.Series(frame.index, copy=False)
        key_source = "index"

    columns = []
    for pos, name in enumerate(frame.columns):
        series = frame.iloc[:, pos]
        dtype = str(series.dtype)
        inf_count = None
        if pd.api.types.is_float_dtype(series.dtype):
            inf_count = int(np.isinf(series.to_numpy(dtype=np.float64, na_value=np.nan)).sum())
        columns.append({"position": pos, "label": repr(name), "dtype": dtype,
                        "null_rows": int(series.isna().sum()), "infinite_rows": inf_count,
                        "probe_supported": _supported(series)})
    key_stats = _key_stats(key) if key is not None else {"status": "NOT RUN"}
    summary = {
        "shape": [int(frame.shape[0]), int(frame.shape[1])],
        "dtype_counts": dict(sorted(Counter(c["dtype"] for c in columns).items())),
        "index_type": type(frame.index).__name__,
        "index_levels": int(frame.index.nlevels),
        "index_unique": bool(frame.index.is_unique),
        "columns_unique": bool(frame.columns.is_unique),
        "columns_with_nulls": sum(c["null_rows"] > 0 for c in columns),
        "columns_with_infinities": sum((c["infinite_rows"] or 0) > 0 for c in columns),
        "probe_unsupported_columns": sum(not c["probe_supported"] for c in columns),
        "structure_status": "PASS" if not frame.empty and frame.columns.is_unique else "FAIL",
        "key_source": key_source,
        "key_check": key_stats,
        "report_written": report_dir is not None,
    }
    if report_dir is not None:
        directory = Path(report_dir)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = directory / f"frame_schema_{stamp}_{uuid4().hex[:12]}.json"
        report = {"label": label, "summary": summary, "columns": columns,
                  "index_names": [repr(x) for x in frame.index.names],
                  "index_dtypes": [str(frame.index.get_level_values(i).dtype)
                                   for i in range(frame.index.nlevels)],
                  "column_index_names": [repr(x) for x in frame.columns.names],
                  "key_label": repr(key.name) if key is not None else None}
        # Exclusive creation, owner-only permissions on POSIX; never overwrite.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return summary


def probe_sqlite(frame: pd.DataFrame, *, max_cells: int = 2_000_000) -> dict:
    """Full in-memory roundtrip for supported simple dtypes. Not a storage implementation.

    Metadata stays in memory; actual names are not used as SQL identifiers.
    Unsupported types and oversized frames are explicitly NOT RUN, never sampled.
    """
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("Expected a pandas DataFrame")
    if frame.empty or not frame.columns.is_unique:
        return {"status": "NOT RUN", "reason": "empty_or_duplicate_columns"}
    if isinstance(frame.index, pd.MultiIndex) or isinstance(frame.columns, pd.MultiIndex):
        return {"status": "NOT RUN", "reason": "multiindex_requires_contract"}
    if frame.shape[0] * (frame.shape[1] + 1) > max_cells:
        return {"status": "NOT RUN", "reason": "cell_limit"}
    index_series = pd.Series(frame.index, copy=False)
    if type(frame.index) not in (pd.Index, pd.RangeIndex) or not _supported(index_series):
        return {"status": "NOT RUN", "reason": "unsupported_index"}
    unsupported = sum(not _supported(frame.iloc[:, i]) for i in range(frame.shape[1]))
    if unsupported:
        return {"status": "NOT RUN", "reason": "unsupported_dtype", "columns": unsupported}
    aliases = [f"c{i}" for i in range(frame.shape[1])]
    original_dtypes = list(frame.dtypes)
    payload = frame.copy(deep=False)
    payload.columns = aliases
    payload = payload.reset_index(drop=True)
    payload.insert(0, "row_index", index_series.array)
    sql_types = {}
    for col, dtype in payload.dtypes.items():
        sql_types[col] = {"int64": "INTEGER", "float64": "REAL", "bool": "INTEGER"}.get(str(dtype), "TEXT")
    try:
        with closing(sqlite3.connect(":memory:")) as connection:
            payload.to_sql("probe", connection, index=False, dtype=sql_types, if_exists="fail")
            restored = pd.read_sql_query("SELECT * FROM probe ORDER BY rowid", connection)
        index_values = restored.pop("row_index").astype(index_series.dtype)
        pd.testing.assert_series_equal(index_values, index_series.reset_index(drop=True),
                                       check_exact=True, check_names=False)
        for col, dtype in zip(aliases, original_dtypes):
            restored[col] = restored[col].astype(dtype)
        if isinstance(frame.index, pd.RangeIndex):
            restored.index = pd.RangeIndex(frame.index.start, frame.index.stop,
                                           frame.index.step, name=frame.index.name)
        else:
            restored.index = pd.Index(index_values.array, dtype=frame.index.dtype,
                                      name=frame.index.name)
        restored.columns = frame.columns.copy()
        pd.testing.assert_frame_equal(frame, restored, check_exact=True,
                                      check_dtype=True, check_index_type=True,
                                      check_column_type=True)
        # pandas equality treats -0.0 and +0.0 as equal; detect sign loss separately.
        for before, after in [(index_series, index_values), *(
            (frame.iloc[:, i], restored.iloc[:, i]) for i in range(frame.shape[1]))]:
            if str(before.dtype) == "float64":
                a, b = before.to_numpy(), after.to_numpy()
                zero = a == 0.0
                if not np.array_equal(np.signbit(a[zero]), np.signbit(b[zero])):
                    return {"status": "FAIL", "reason": "signed_zero_changed"}
    except Exception as exc:
        # Do not disclose exception messages, column labels, or actual row values.
        return {"status": "FAIL", "reason": "roundtrip_error", "error_type": type(exc).__name__}
    return {"status": "PASS", "rows": int(frame.shape[0]), "columns": int(frame.shape[1]),
            "sqlite_version": sqlite3.sqlite_version, "metadata_in_memory": True}
