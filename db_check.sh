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


exec("""
from pathlib import Path
from pprint import pprint
from time import perf_counter

from merge_all import (
    ExcelDatabase,
    Common,
    PreProcessorLOT
)

from source.module.merge_adapter import (
    build_shadow_request
)

manager, ctx = build_shadow_request(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous
)

key = manager.lot_column
reference = merge_result.frame

# 1. HEAT LOT_TRACKING 경로 확보
value = folder_dict["01"]

paths = (
    list(value)
    if isinstance(value, (list, tuple))
    else [value]
)

assert len(paths) == 1, "AMBIGUOUS_HEAT_PATH"

start = perf_counter()

# 2. 기존 업무 로더 재사용
heat_lot = ExcelDatabase().get_process_data(
    Common._lot_params(Path(paths[0]))
    | {"header_line": [0, 1, 2, 3]}
)

raw = heat_lot.data_df

# 3. 최초 등장 순서 기준 LOT 후보
raw_lots = tuple(
    raw[key].dropna().drop_duplicates()
)

# 4. 기존 LOT 전처리 재사용
processed = PreProcessorLOT().process(
    heat_lot,
    procs="heat"
)

lots = processed[key].explode()

processed_lots = tuple(
    lots.dropna().drop_duplicates()
)

elapsed = perf_counter() - start

# 5. 기존 MergeAll 최종 결과
expected = tuple(reference[key])

def compare(candidate):
    return {
        "count": len(candidate),
        "same_set": set(candidate) == set(expected),
        "same_order": candidate == expected,
        "missing": len(set(expected) - set(candidate)),
        "extra": len(set(candidate) - set(expected))
    }

pprint({
    "reference_count": len(expected),
    "raw_candidate": compare(raw_lots),
    "processed_candidate": compare(processed_lots),
    "extract_seconds": round(elapsed, 6)
}, sort_dicts=False)

""", {**globals(), **locals()})


exec("""
from pprint import pprint
from time import perf_counter

from source.module.merge_adapter import build_shadow_request
from source.module.merge_adapter_v3 import (
    ordered_lots_n87,
    ACTIVE_POLICIES
)
from source.module.merge_manager import resolve_product
from source.module.active_cache import (
    ReturnContract,
    ActivePolicy,
    approval_identity,
    prepare_active
)

manager, ctx = build_shadow_request(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous
)

route = resolve_product(
    ctx.product_code,
    ctx.variant,
    manager.rules,
    allow_family=False
)

reference = merge_result.frame

start = perf_counter()
lots = ordered_lots_n87(ctx)
elapsed = perf_counter() - start

contract = ReturnContract.from_frame(
    reference,
    lot_column=manager.lot_column,
    lot_index=manager.lot_index
)

policy = ActivePolicy(
    identity=approval_identity(ctx, route.product),
    contract=contract,
    ordered_lots=ordered_lots_n87
)

prepared = prepare_active(
    manager,
    lambda: ctx,
    "lot",
    policy
)

pprint({
    "status": merge_result.status,
    "reason": merge_result.reason,
    "exact_mapping": route.exact,
    "lot_count": len(lots),
    "same_order": lots == tuple(
        reference[manager.lot_column]
    ),
    "return_contract": contract.accepts(reference, lots),
    "prepared_lots_match": prepared.lots == lots,
    "active_policies_empty": not bool(ACTIVE_POLICIES),
    "extract_seconds": round(elapsed, 6)
}, sort_dicts=False)

""", {**globals(), **locals()})
