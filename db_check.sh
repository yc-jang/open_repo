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

exec("""
from pathlib import Path
from tempfile import TemporaryDirectory
from statistics import median
from time import perf_counter
from unittest.mock import patch
from copy import deepcopy
from pprint import pprint

from source.module import merge_adapter as legacy
from source.module import merge_adapter_v3 as v3

from source.module.active_cache import (
    ActivePolicy,
    LotApproval,
    ReturnContract,
    approval_identity
)

from source.module.merge_manager import (
    RequestApproval,
    resolve_product,
    _same_frame
)


def trial_v3(files, code, version, variant, reference):

    files = deepcopy(files)

    # 1. 기존 제품 및 반환 계약 확인
    manager, ctx = legacy.build_shadow_request(
        files, code, version, variant
    )

    route = resolve_product(
        ctx.product_code,
        ctx.variant,
        manager.rules,
        allow_family=False
    )

    assert route.exact
    assert route.product == "N87_Bulk_A"
    assert not v3.ACTIVE_POLICIES

    root = Path(manager.root)

    assert root.is_absolute()
    assert root.is_dir()
    assert not root.is_symlink()

    baseline = reference.copy(deep=True)

    contract = ReturnContract.from_frame(
        baseline,
        lot_column=manager.lot_column,
        lot_index=manager.lot_index
    )

    # 2. 실제 LOT 추출 및 성능 측정
    start = perf_counter()

    lots = v3.ordered_lots_n87(ctx)

    extract_s = perf_counter() - start

    assert contract.accepts(baseline, lots)

    # 3. 시험 전용 정책 생성
    # TEST ONLY - NOT PRODUCTION APPROVAL

    policy = ActivePolicy(
        identity=approval_identity(
            ctx, route.product
        ),
        contract=contract,
        request_approval=RequestApproval(
            True, True, True,
            True, True, True
        ),
        lot_approval=LotApproval(
            True, True, True, True
        ),
        ordered_lots=v3.ordered_lots_n87
    )

    # 4. MergeAll 실행 횟수 검증
    original_execute = v3.execute_active

    calls = 0
    hit_phase = False

    def counted_execute(
        manager,
        calculate,
        context_factory,
        **kwargs
    ):
        def counted_calculate():
            nonlocal calls

            if hit_phase:
                raise AssertionError(
                    "HIT_CALLED_MERGEALL"
                )

            calls += 1
            return calculate()

        return original_execute(
            manager,
            counted_calculate,
            context_factory,
            **kwargs
        )

    def run():
        start = perf_counter()

        result = v3.load_merged_data(
            files, code, version, variant
        )

        elapsed = perf_counter() - start

        _same_frame(baseline, result.frame)

        return result, elapsed

    # 5. 실제 v3 MISS / HIT 검증
    with TemporaryDirectory(
        prefix="v3-lot-trial-",
        dir=root
    ) as tmp:

        with (
            patch.object(
                legacy,
                "CACHE_ROOT",
                Path(tmp)
            ),
            patch.dict(
                v3.ACTIVE_POLICIES,
                {
                    (ctx.product_code, ctx.variant):
                    ("lot", policy)
                },
                clear=True
            ),
            patch.object(
                v3,
                "execute_active",
                counted_execute
            )
        ):

            miss, miss_s = run()

            assert (
                miss.status,
                miss.reason,
                calls
            ) == ("MISS_SAVED", "", 1), (
                miss.status, miss.reason, calls
            )

            hit_phase = True
            hit_times = []

            for _ in range(3):

                hit, elapsed = run()

                assert (
                    hit.status,
                    hit.reason,
                    calls
                ) == ("LOT_HIT", "", 1), (
                    hit.status, hit.reason, calls
                )

                hit_times.append(elapsed)

    # 6. 기존 운영 설정 복원 확인
    assert not v3.ACTIVE_POLICIES
    assert legacy.CACHE_ROOT == root

    return {
        "status": "PASS",
        "miss_status": miss.status,
        "hit_status": hit.status,
        "merge_calls": calls,
        "hit_merge_calls": 0,
        "extract_s": extract_s,
        "miss_s": miss_s,
        "hit_median_s": median(hit_times),
        "hit_min_s": min(hit_times),
        "hit_max_s": max(hit_times),
        "policy_restored": not bool(
            v3.ACTIVE_POLICIES
        ),
        "activation": "NOT_AUTHORIZED"
    }


report = trial_v3(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous,
    merge_result.frame
)

pprint(report, sort_dicts=False)

""", {**globals(), **locals()})
