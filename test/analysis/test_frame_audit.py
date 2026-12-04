import json
from pathlib import Path
import runpy

import numpy as np
import pandas as pd
import pytest

MOD = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/analysis/frame_audit.py"))
audit_frame = MOD["audit_frame"]
probe_sqlite = MOD["probe_sqlite"]


def test_wide_frame_and_private_report(tmp_path):
    df = pd.DataFrame({"secret_key": ["0001", "0002"], **{
        f"secret_feature_{i}": [float(i), np.nan] if i % 2 else [i, i + 1]
        for i in range(113)}})
    before = df.copy(deep=True)
    summary = audit_frame(df, lot_position=0, report_dir=tmp_path)
    assert summary["shape"] == [2, 114]
    assert summary["key_check"]["status"] == "PASS"
    assert "secret_" not in json.dumps(summary)
    report = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert report["columns"][0]["label"] == "'secret_key'"
    assert "0001" not in json.dumps(report)
    assert probe_sqlite(df)["status"] == "PASS"
    pd.testing.assert_frame_equal(df, before)


def test_invalid_keys():
    df = pd.DataFrame({"k": ["a", "a", None, " ", " b ", 42]})
    key = audit_frame(df, lot_column="k")["key_check"]
    assert key == {"status": "FAIL", "null_rows": 1, "blank_rows": 1,
                   "duplicate_rows": 2, "padded_rows": 2, "non_text_rows": 1}


def test_index_and_exact_integer_float_values():
    df = pd.DataFrame({"i": [2**63-1, -2**63, 2**53+1],
                       "f": [np.nan, np.inf, -np.inf], "text": ["한글", None, "0002"],
                       "flag": [True, False, True]}, index=pd.Index(["01", "02", "03"], name="key"))
    assert audit_frame(df, lot_index=True)["key_check"]["status"] == "PASS"
    assert probe_sqlite(df)["status"] == "PASS"


def test_boundary_cases():
    duplicate = pd.DataFrame([[1, 2]], columns=["a", "a"])
    assert audit_frame(duplicate)["structure_status"] == "FAIL"
    assert probe_sqlite(duplicate)["status"] == "NOT RUN"
    assert audit_frame(pd.DataFrame())["structure_status"] == "FAIL"
    assert probe_sqlite(pd.DataFrame({"a": pd.Series([1, None], dtype="Int64")}))["status"] == "NOT RUN"
    assert probe_sqlite(pd.DataFrame({"a": [1, 2]}), max_cells=1)["reason"] == "cell_limit"
    assert probe_sqlite(pd.DataFrame({"a": ["x", np.nan]}))["status"] == "NOT RUN"
    with pytest.raises(ValueError):
        audit_frame(duplicate, lot_column="a")
    with pytest.raises(ValueError):
        audit_frame(duplicate, lot_column="a", lot_index=True)


def test_string_and_nondefault_range_index():
    df = pd.DataFrame({"s": pd.array(["x", None, "0001"], dtype="string"),
                       "v": [1.5, 2.25, 3.75]}, index=pd.RangeIndex(9, 0, -3, name="n"))
    assert probe_sqlite(df)["status"] == "PASS"
    assert audit_frame(df, lot_index=True)["key_check"]["status"] == "REVIEWED"


def test_signed_zero_not_silently_lost():
    result = probe_sqlite(pd.DataFrame({"v": [-0.0, 1.0]}))
    assert result["status"] == "PASS" or result == {"status": "FAIL", "reason": "signed_zero_changed"}
