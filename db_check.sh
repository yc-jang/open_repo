exec("""
from contextlib import closing
from source.storage.merged_store import MergedStore, RequestKey
from source.module.merge_manager import _same_frame

old_store = MergedStore(old.path)
new_store = MergedStore(new.path)

with closing(old_store._connect(readonly=True)) as db:
    keys = db.execute(
        "SELECT namespace, signature FROM cache_requests"
    ).fetchall()

assert len(keys) == 1, "Unexpected v1 request count"

before = old_store.load(RequestKey(*keys[0]))
after = new_store.load(new.key)

assert before is not None, "V1 LOAD FAIL"
assert after is not None, "V2 LOAD FAIL"

print("01. V1 LOAD          : PASS")
print("02. V2 LOAD          : PASS")

assert before.shape == after.shape, "Shape mismatch"
print("03. SHAPE            : PASS")

assert before.columns.is_unique
assert after.columns.is_unique
assert set(before.columns) == set(after.columns)
print("04. COLUMN SET       : PASS")

_same_frame(merge_result.frame, after)
print("05. V2 ROUNDTRIP     : PASS")

_same_frame(
    after.reindex(columns=before.columns),
    before
)
print("06. DATA EQUIVALENCE : PASS")

print("============================")
print("FINAL RESULT        : PASS")
print("============================")
""")
