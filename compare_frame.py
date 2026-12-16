exec("""
import pandas as pd

from source.module.merge_adapter import build_shadow_request
from source.storage.merged_store import MergedStore
from tools.validation.lot_independence import compare_run_frames

assert merge_result.status == "SHADOW_SAVED", "SHADOW_NOT_SAVED"

reference = merge_result.frame.copy(deep=True)

manager, ctx = build_shadow_request(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous
)

key = manager.lot_column

assert not manager.lot_index and key is not None
assert type(reference.index) is pd.RangeIndex
assert reference.index.equals(pd.RangeIndex(len(reference)))
assert len(reference) >= 4

# 1. 기존 SQLite DB 읽기 전용 조회
prepared = manager._prepare(lambda: ctx, "shadow")

restored = MergedStore(prepared.path).load(prepared.key)

assert restored is not None, "EXACT_REQUEST_NOT_AVAILABLE"

roundtrip = compare_run_frames(
    reference, restored, lot_column=key
)

assert roundtrip["status"] == "PASS", "DB_ROUNDTRIP_MISMATCH"

# 2. 메모리에서 두 그룹으로 분리
source_a = restored.iloc[::2].copy()
source_b = restored.iloc[1::2].copy()

# 3. LOT Key 기반 데이터 풀 생성
pool = pd.concat(
    [source_a, source_b],
    ignore_index=True
).set_index(
    key,
    drop=False,
    verify_integrity=True
)

# 4. LOT 조합 및 반환 계약 비교
def verify(positions):
    expected = reference.iloc[positions].copy()
    expected.index = pd.RangeIndex(
        len(expected),
        name=reference.index.name
    )

    candidate = pool.loc[
        expected[key].tolist()
    ].copy()

    candidate.index = pd.RangeIndex(
        len(candidate),
        name=reference.index.name
    )

    return compare_run_frames(
        expected,
        candidate,
        lot_column=key
    )["status"]

# 5. 최종 검증
results = {
    "db_roundtrip": roundtrip["status"],
    "full_reconstruction": verify(
        list(range(len(reference)))
    ),
    "subset_reconstruction": verify(
        [0, 1, len(reference)-2, len(reference)-1]
    )
}

print(results)

assert all(v == "PASS" for v in results.values())

""", {**globals(), **locals()})
