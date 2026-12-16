exec("""
import pandas as pd
from pprint import pprint

from source.module.merge_adapter import build_shadow_request
from source.module.merge_adapter_v3 import ACTIVE_POLICIES
from source.module.merge_manager import resolve_product
from source.module.active_cache import ReturnContract

scope = dict(globals())

manager, ctx = build_shadow_request(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous
)

reference = merge_result.frame
key = manager.lot_column
reference_lots = tuple(reference[key])

# 반환 Schema 계약
contract = ReturnContract.from_frame(
    reference,
    lot_column=key,
    lot_index=manager.lot_index
)

# 정확한 제품 매핑 확인
try:
    route = resolve_product(
        ctx.product_code,
        ctx.variant,
        manager.rules,
        allow_family=False
    )
    exact_mapping = True
except ValueError:
    exact_mapping = False

# 현재 변수에서 LOT 목록 후보 탐색
candidates = []

for name, obj in scope.items():

    if isinstance(obj, pd.DataFrame):
        if obj is reference or key not in obj.columns:
            continue
        if not obj.columns.is_unique:
            continue
        values = obj[key].tolist()

    elif isinstance(obj, (pd.Series, pd.Index)):
        values = obj.tolist()

    elif isinstance(obj, (list, tuple)):
        values = list(obj)

    else:
        continue

    if not values or not all(type(x) is str for x in values):
        continue

    if set(values) == set(reference_lots):
        candidates.append({
            "variable": name,
            "rows": len(values),
            "unique": len(values) == len(set(values)),
            "same_order": tuple(values) == reference_lots
        })

pprint({
    "rows": len(reference),
    "columns": reference.shape[1],
    "return_contract": contract.accepts(
        reference, reference_lots
    ),
    "exact_product_mapping": exact_mapping,
    "active_policies_empty": not bool(ACTIVE_POLICIES),
    "lot_candidates": candidates
}, sort_dicts=False)

""", {**globals(), **locals()})
