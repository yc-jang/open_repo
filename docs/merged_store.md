# Generic merged-store kit — v0.1

Purpose: independent SQLite storage/lookup foundation, not automatic Cache activation. No company code, inputs, column names, model, or database is included. Existing baseline snapshot tool remains unchanged. Install only the two Python files at their original relative paths after checking that neither already exists. No new dependencies (existing pandas/numpy/pytest; stdlib sqlite3).

## Files
- `source/storage/merged_store.py` — exact-request fingerprint and product/schema-local SQLite store.
- `test/storage/test_merged_store.py` — synthetic tests.

## First server verification
From the project root:

```bash
.venv/bin/python -m pytest -q test/storage/test_merged_store.py
```

Expected: 14 passed. Tests create only temporary synthetic DBs. No existing application database is read or modified. Do not add the README or archive to a source directory. No repository publication is performed by the module.

## Generic API illustration (synthetic)

```python
from source.storage.merged_store import MergedStore, request_key

# The caller supplies a verified product, algorithm/environment identity,
# schema version, authorized access scope, source mode, options, and ALL files.
# Do not use these example labels as production configuration.
key = request_key(
    {'input': '/approved/example/input.csv'},
    product='example-product', calculation_version='example-build',
    schema_version='1', access_scope='example-scope',
    source_mode='actual', options={'version': 0, 'flag': False},
)
# example_frame is an already-computed synthetic nonempty pandas frame.
store = MergedStore.create('/approved/example/new_cache.db', example_frame,
                           lot_column='example_key')
store.save(key, example_frame, lot_column='example_key')
restored = store.load(key)
```

`create` requires a new path, publishes atomically, and rejects existing files. To open an existing compatible store use `MergedStore(path)`. Do not open or migrate baseline DBs with this class. `load` is a low-level lookup, not permission to skip a calculation. The subsequent manager must start in shadow mode, compute with the unchanged existing function, and separately verify the request contract before enabling hits. Do not call `create` repeatedly at the same path. Errors from this module must be distinguished from original calculation errors by the caller; never replace a failed calculation with stale data.

## Contracts and current limitations
- Product/schema-local physical wide table with actual DataFrame column names; row-level namespace isolates options/product/code/source mode/access-scope labels. Scope labels are not authentication; caller must enforce real access/permissions.
- Full result upsert and request metadata/membership in one transaction; requested rows are updated, outside rows remain. Latest rows are used only by a request with matching revision and complete membership. Overlap invalidates older request lookup conservatively; no cross-request LOT reuse. Old request metadata retention/cleanup and historical payloads are not implemented.
- Fingerprint includes file roles, mapping order, list order, paths, SHA256 bytes, explicit options and identity labels. By default absolute file paths are significant; normalized root-relative labels are optional only if path-independent calculation is proven. File map must cover all read dependencies, including external references, runtime/config/environment and optional-file presence; caller must prove input bundle finalized/immutable and check identity before/after original calculation. File hashing is not an atomic multi-file snapshot and cannot detect every concurrent rewrite. Unknown input form or missing file rejects cache key. Do not treat identical hashes alone as proof of determinism or safe bypass.
- The caller must provide a calculation version that includes relevant code/configuration/environment identity; exact product-code mapping and input selection remain integration contracts. No role names or product heuristics are hardcoded.
- Nonempty DataFrames with float64/int64/string-or-None object, simple Index/RangeIndex, and unique unpadded string LOT keys in column or index. Exact stored result is checked inside transaction before commit. Unsupported attrs/flags/dtypes, empty frame, schema changes, duplicate keys and lossy roundtrips fail explicitly, without silently changing values. Signed zero is rejected if SQLite changes it. Different schemas require an explicitly planned store/migration; no silent alteration. No attrs serialization, diagnostic replay, data lineage, model version integration, expiry, backup/restore orchestration, single-flight or cache manager in this release. This is intentionally limited to Phase 1 Base storage.
- Local same-host SQLite WAL only; caller chooses authorized path and directory permissions. No network or external synchronization. Concurrent thread tests are synthetic; multi-process server behavior still requires testing. No existing workflow integration yet.

## Verification performed on build environment
Python 3.13.5, pandas 2.2.3, numpy 2.3.5, SQLite 3.46.1, pytest 9.0.2: 14 synthetic tests passed. Covers exact values/NaN/large integers, index/order, full overlapping upsert, namespace isolation, request overwrite, schema and attrs rejection, transaction rollback, baseline protection, fingerprints, and concurrent disjoint/overlapping writes. Server tests and actual run integration NOT RUN. Do not declare Phase 1 complete on synthetic evidence alone.
