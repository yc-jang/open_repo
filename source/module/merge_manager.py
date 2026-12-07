"""Generic exact-request coordinator. Shadow is not authorization to serve cached data."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable, Literal, Mapping, Sequence

import pandas as pd
import numpy as np

from source.storage.merged_store import MergedStore, RequestKey, request_key


Mode = Literal['off', 'shadow', 'request']


@dataclass(frozen=True)
class ProductRule:
    code: str
    variant: bool
    product: str
    match: Literal['exact', 'contains'] = 'exact'


@dataclass(frozen=True)
class ProductRoute:
    product: str
    exact: bool


def resolve_product(code: str, variant: bool, rules: Sequence[ProductRule], *,
                    allow_family: bool = False) -> ProductRoute:
    """Exact rules take precedence. Family rules are provisional, shadow only."""
    if type(code) is not str or not code or code != code.strip() or type(variant) is not bool:
        raise ValueError('Invalid product identity or variant')
    for rule in rules:
        if (type(rule.code) is not str or not rule.code or rule.code != rule.code.strip()
                or type(rule.variant) is not bool or rule.match not in ('exact', 'contains')
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', rule.product)):
            raise ValueError('Invalid product rule')
    matches = [r for r in rules if r.variant == variant and r.match == 'exact' and r.code == code]
    if not matches and allow_family:
        matches = [r for r in rules if r.variant == variant and r.match == 'contains' and r.code in code]
    if len(matches) != 1:
        raise ValueError('Unknown or ambiguous product')
    return ProductRoute(matches[0].product, matches[0].match == 'exact')


@dataclass(frozen=True)
class RequestContext:
    product_code: str
    variant: bool
    files: dict
    calculation_version: str
    schema_version: str
    access_scope: str
    source_mode: str
    options: dict
    access_verified: bool = False


@dataclass(frozen=True)
class RequestApproval:
    """Assertions by the integrating owner, not automatic verification or authentication."""
    dependencies_complete: bool = False
    immutable_inputs: bool = False
    deterministic: bool = False
    side_effects_safe: bool = False
    version_identity_verified: bool = False
    result_contract_verified: bool = False

    def ready(self) -> bool:
        return all(v is True for v in (self.dependencies_complete, self.immutable_inputs,
                    self.deterministic, self.side_effects_safe, self.version_identity_verified,
                    self.result_contract_verified))


@dataclass(frozen=True)
class MergeResult:
    frame: pd.DataFrame
    status: str
    reason: str = ''


@dataclass(frozen=True)
class _Prepared:
    path: Path
    key: RequestKey


def _same_frame(a, b):
    pd.testing.assert_frame_equal(a, b, check_exact=True, check_dtype=True,
                                  check_index_type=True, check_column_type=True)
    pairs = [(pd.Series(a.index), pd.Series(b.index))]
    pairs.extend((a.iloc[:, i], b.iloc[:, i]) for i in range(a.shape[1]))
    for x, y in pairs:
        if str(x.dtype) == 'float64':
            xv, yv = x.to_numpy(), y.to_numpy()
            mask = xv == 0.0
            if not np.array_equal(np.signbit(xv[mask]), np.signbit(yv[mask])):
                raise AssertionError('Signed zero mismatch')


class MergeManager:
    """Runs the original callable once on OFF/MISS/bypass, never catches its errors.

    The context factory must be pure, return the current complete input map/options,
    and be called under the caller's input stability and authorization contract.
    The optional result validator must be pure and return a native bool.
    Shadow observations are isolated physically and cannot be used for REQUEST hits.
    No actual source paths, input values or exception text are returned in diagnostics.
    """
    def __init__(self, cache_root: str | Path, rules: Sequence[ProductRule], *,
                 lot_column: str | None = None, lot_index: bool = False):
        if (lot_column is not None) == bool(lot_index):
            raise ValueError('Select exactly one LOT key source')
        self.root = Path(cache_root)
        self.rules = tuple(rules)
        self.lot_column = lot_column
        self.lot_index = lot_index

    def _prepare(self, context_factory, mode):
        c = context_factory()
        if not isinstance(c, RequestContext) or c.access_verified is not True:
            raise ValueError('Authorized context required')
        route = resolve_product(c.product_code, c.variant, self.rules, allow_family=mode == 'shadow')
        if mode == 'request' and not route.exact:
            raise ValueError('Exact product mapping required')
        if not self.root.is_absolute() or not self.root.is_dir():
            raise ValueError('Existing approved absolute cache root required')
        root = self.root.resolve(strict=True)
        # Do not follow a phase or DB symlink. Caller controls directory ownership/ACLs.
        phase = root / mode
        path = phase / (route.product + '.db')
        if phase.is_symlink() or path.is_symlink() or (phase.exists() and not phase.is_dir()):
            raise ValueError('Unsafe store location')
        # Preserve the full code even under a provisional family mapping. Do not conflate codes.
        key = request_key(c.files, product=route.product,
                          calculation_version=c.calculation_version,
                          schema_version=c.schema_version, access_scope=c.access_scope,
                          source_mode=c.source_mode,
                          options={'manager_format': 1, 'mode': mode, 'product_code': c.product_code,
                                   'variant': c.variant, 'lot_column': self.lot_column,
                                   'lot_index': self.lot_index, 'options': c.options})
        return _Prepared(path, key)

    def _open_or_create(self, prepared, frame):
        path = prepared.path
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError('Unsafe store location')
        if path.exists():
            return MergedStore(path)
        try:
            return MergedStore.create(path, frame, lot_column=self.lot_column, lot_index=self.lot_index)
        except FileExistsError:
            # Another process may have published a compatible store first.
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError('Unsafe store location') from None
            return MergedStore(path)

    def execute(self, calculate: Callable[[], pd.DataFrame], context_factory: Callable[[], RequestContext], *,
                mode: Mode = 'off', approval: RequestApproval | None = None,
                validate_result: Callable[[pd.DataFrame], bool] | None = None) -> MergeResult:
        if mode == 'off':
            return MergeResult(calculate(), 'OFF')
        if mode not in ('shadow', 'request'):
            raise ValueError('Unknown execution mode')
        # Approval and validator are mandatory for actual bypass; never auto-promote shadow.
        if mode == 'request' and (not isinstance(approval, RequestApproval) or not approval.ready()
                                  or validate_result is None):
            return MergeResult(calculate(), 'BYPASS', 'request_not_approved')
        prepared = None
        store = None
        previous = None
        reason = ''
        try:
            prepared = self._prepare(context_factory, mode)
            if prepared.path.exists():
                store = MergedStore(prepared.path)
                previous = store.load(prepared.key)
            if mode == 'request' and previous is not None:
                if validate_result(previous) is not True:
                    reason = 'cached_result_rejected'
                elif self._prepare(context_factory, mode) != prepared:
                    reason = 'input_changed_before_hit'
                else:
                    return MergeResult(previous, 'REQUEST_HIT')
        except Exception as exc:
            reason = 'lookup_' + type(exc).__name__
        # The business callable is intentionally OUTSIDE all cache exception handlers.
        frame = calculate()
        if reason:
            return MergeResult(frame, 'BYPASS', reason)
        try:
            if validate_result is not None and validate_result(frame) is not True:
                return MergeResult(frame, 'BYPASS', 'result_rejected')
            if self._prepare(context_factory, mode) != prepared:
                return MergeResult(frame, 'BYPASS', 'input_changed_during_calculation')
            if mode == 'shadow' and previous is not None:
                try:
                    _same_frame(frame, previous)
                except AssertionError:
                    return MergeResult(frame, 'SHADOW_DIVERGENCE', 'same_key_different_result')
            store = store or self._open_or_create(prepared, frame)
            # Store verifies exact roundtrip within its atomic write transaction.
            store.save(prepared.key, frame, lot_column=self.lot_column, lot_index=self.lot_index)
        except Exception as exc:
            return MergeResult(frame, 'BYPASS', 'save_' + type(exc).__name__)
        return MergeResult(frame, 'SHADOW_SAVED' if mode == 'shadow' else 'MISS_SAVED')
