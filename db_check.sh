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
exec("""
from source.module.merge_adapter import build_shadow_request
from source.module.merge_manager import _same_frame
from source.storage.merged_store import MergedStore

am, ac = build_shadow_request(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous
)

a_old = manager._prepare(
    lambda: request_context, "shadow"
)
a_new = am._prepare(
    lambda: ac, "shadow"
)

assert a_old.path == a_new.path, "DB PATH MISMATCH"
print("01. DB PATH   : PASS")

assert a_old.key.namespace == a_new.key.namespace
print("02. NAMESPACE : PASS")

assert a_old.key.signature == a_new.key.signature
print("03. SIGNATURE : PASS")

assert merge_result.status == "SHADOW_SAVED"

saved = MergedStore(a_new.path).load(a_new.key)
assert saved is not None, "DB LOAD FAIL"

_same_frame(merge_result.frame, saved)
print("04. ROUNDTRIP : PASS")

print("======================")
print("FINAL RESULT  : PASS")
print("======================")
""")
