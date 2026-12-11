exec("""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from statistics import median
from copy import deepcopy

from merge_all import MergeAll
from source.module.merge_adapter import build_shadow_request
from source.module.merge_manager import (
    MergeManager, ProductRule, RequestApproval,
    resolve_product, _same_frame
)

def request_hit_trial(
    folder_dict, semi_prod_code, version, is_anhydrous
):
    files = deepcopy(folder_dict)

    base, ctx = build_shadow_request(
        files, semi_prod_code, version, is_anhydrous
    )

    route = resolve_product(
        ctx.product_code, ctx.variant,
        base.rules, allow_family=True
    )

    root = base.root
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise ValueError("APPROVED_TEST_ROOT_REQUIRED")

    # TEST ONLY - Not production approval
    approval = RequestApproval(
        True, True, True, True, True, True
    )

    calls = 0
    reference = None

    def calculate():
        nonlocal calls, reference
        calls += 1
        frame = MergeAll(files, version).load_files(
            is_anhydrous=is_anhydrous
        )
        reference = frame.copy(deep=True)
        return frame

    def forbidden():
        raise AssertionError("HIT_ATTEMPT_CALLED_MERGEALL")

    def validate(frame):
        try:
            _same_frame(reference, frame)
        except AssertionError:
            return False
        return True

    with TemporaryDirectory(
        prefix="hit-test-", dir=root
    ) as tmp:

        manager = MergeManager(
            Path(tmp),
            (ProductRule(
                ctx.product_code,
                ctx.variant,
                route.product
            ),),
            lot_column=base.lot_column,
            lot_index=base.lot_index
        )

        key = manager._prepare(lambda: ctx, "request")

        start = perf_counter()

        miss = manager.execute(
            calculate,
            lambda: ctx,
            mode="request",
            approval=approval,
            validate_result=validate
        )

        miss_s = perf_counter() - start

        assert miss.status == "MISS_SAVED", (
            miss.status, miss.reason
        )
        assert calls == 1

        print("FIRST:", miss.status)

        times = []

        for i in range(5):
            start = perf_counter()

            hit = manager.execute(
                forbidden,
                lambda: ctx,
                mode="request",
                approval=approval,
                validate_result=validate
            )

            times.append(perf_counter() - start)

            assert hit.status == "REQUEST_HIT"
            assert validate(hit.frame)
            assert manager._prepare(
                lambda: ctx, "request"
            ) == key

            print(f"HIT {i+1}: {hit.status}")

        print("MergeAll calls:", calls)
        print("MISS seconds:", round(miss_s, 6))
        print("HIT median seconds:", round(median(times), 6))
        print("FINAL RESULT: PASS")

request_hit_trial(
    folder_dict,
    semi_prod_code,
    version,
    is_anhydrous
)
""", {**globals(), **locals()})
