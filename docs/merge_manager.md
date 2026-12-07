# Generic MergeManager v0.1

Requires the existing generic `source/storage/merged_store.py` v0.1. This package adds only a coordinator and synthetic tests. No business source, real input, model, DB, or product mapping is included. No new dependency installation is required.

## Install and test

Place the two Python files at their original relative paths, without overwriting unrelated files. From the project root:

```bash
.venv/bin/python -m pytest -q test/module/test_merge_manager.py test/storage/test_merged_store.py
```

Expected: **46 passed** (32 manager + 14 store tests). Temporary synthetic databases only; no production database is opened. The existing store source is not included or modified.

## API example (synthetic; not production configuration)

```python
from pathlib import Path
from source.module.merge_manager import MergeManager, ProductRule, RequestContext

# Existing approved private, same-host directory; caller manages permissions.
manager = MergeManager(Path('/approved/local/cache'),
                       [ProductRule('EX-01', False, 'example_a')],
                       lot_column='example_key')

def context():
    return RequestContext(
        product_code='EX-01', variant=False,
        files={'input': '/approved/local/input.csv'},
        calculation_version='example-shadow-build', schema_version='example-schema',
        access_scope='example-authorized-partition', source_mode='example-actual',
        options={'condition': 1}, access_verified=True,
    )

result = manager.execute(original_calculation, context, mode='shadow')
original_output = result.frame
print(result.status, result.reason)
```

The original callable must perform the entire existing calculation and return its original frame. It is executed exactly once for OFF, Shadow, MISS and bypass, and is never inside a cache exception handler. Its exceptions propagate. OFF (default) does not call the context factory or access a cache. Shadow always returns the actual calculated object, and saves a candidate only when input fingerprints are stable and the store accepts the exact frame. A repeated same-key comparison detects an observed difference; it reports `SHADOW_DIVERGENCE` rather than replacing that candidate. Shadow records cannot be used by request-mode lookups: the two modes have physically separate directories and identity namespaces.

`ProductRule` supports exact matches and explicitly provisional substring matches. Unknown/ambiguous mappings bypass. Full product code and variant are included in identity even for provisional routes. Only exact mapping is accepted in request mode. Product IDs must be safe single filename tokens. `lot_column` or `lot_index=True` is required; the selection also contributes to the request identity. Unsupported frame attrs, empty results, unsupported dtypes, schema mismatch and duplicates are rejected by the existing store without changing the original calculated object. There is no attrs serializer in this release.

## Statuses

- `OFF`: original path only.
- `SHADOW_SAVED`: store's exact transactional roundtrip passed; no serving authorization.
- `SHADOW_DIVERGENCE`: same fingerprint observed with differing output; inspect dependencies and determinism, never promote candidate.
- `BYPASS`: original output returned, cache not used; reason is a sanitized code or exception class. No raw paths, input data or exception text in status. A new empty compatible store may exist if creation succeeded but writing failed.
- `MISS_SAVED`: approved request-mode calculation completed and exact roundtrip passed.
- `REQUEST_HIT`: approved exact-request restoration. Not cross-request individual-item reuse.

## Request-mode gate — do not enable merely because tests pass

The generic API supports request mode for synthetic testing and eventual integration. It requires all explicit `RequestApproval` assertions (`dependencies_complete`, `immutable_inputs`, `deterministic`, `side_effects_safe`, `version_identity_verified`, `result_contract_verified`), a pure result validator returning native `bool`, exact product mapping and an authorized context. These flags are integrator assertions, not independent evidence or authentication. Do not set them until actual workload contracts and regression are verified. The validator must not mutate frames, files or runtime state. Caller must enforce real access control, include all dependencies (including references, configuration, optional-file presence, relevant code/environment), supply a stable finalized input bundle, and provide calculation identity. The context factory is pure and may run more than once; it must reflect the current input map/options. All file roles and ordering matter. Absolute input paths are significant, so identical bytes at different paths may conservatively miss. Two fingerprint checks are not an atomic snapshot and do not replace an immutable input guarantee. Version and access labels are not automatically inferred.

The caller owns path/ACL policy. Use an approved existing absolute cache root, local filesystem, isolated phase dirs and DB filenames; do not expose them to untrusted writers. The manager rejects phase/DB symlinks and relies on the store's format checks and no-overwrite creation. It is not a defense against an attacker with write access to the directory or concurrent path substitution. Keep request and shadow directories distinct and never copy/promote shadow payloads to request mode. Same-input overlapping writes are subject to existing revision and transaction rules. Multi-process stress, single-flight, cleanup/retention, backup/restore, actual workflow side-effect and result completeness validation, lineage and cross-request item-level reuse are separate work. No model or external service integration.

## Build verification

Python 3.13.5 / pandas 2.2.3 / SQLite 3.46.1: 46 synthetic tests passed against the exact existing v0.1 store. Product routing, OFF, Shadow isolation and divergence, explicit gate, exact-request HIT/MISS, input/options/scope/schema/key changes, full UPSERT overlap, business exception propagation, cache failures, unsupported frames, baseline protection and index restoration. Actual server integration, multiprocess and business regression NOT RUN. Do not claim operational deployment from synthetic results.
