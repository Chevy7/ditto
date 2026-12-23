"""PIT target generation, unadjusted bars, corporate actions & futures loading."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, cast

import polars as pl
from ditto_backtest.joint_portfolio_netting import (
    JointBarQuote,
    JointCorporateAction,
    JointSignalSource,
)
from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    FuturesHedgeConfig,
    FuturesHedgeProduct,
)
from ditto_backtest.vectorized.engine import select_rebalance_mask
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.microstructure import (
    AssetClassKind,
    InstrumentMicrostructure,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import (
    FuturesProductRow,
    InstrumentMasterRow,
    ReferenceReaderPort,
)
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.portfolio_store import RebalanceSyncMode
from ditto_strategy.specs.store import EodSignalStorePort, StrategySpecStorePort

from ditto_application.exceptions import (
    AppCommandError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.strategy.service import StrategyService

_FREQ_RANK: dict[str, int] = {"daily": 0, "weekly": 1, "monthly": 2}
_IMPLEMENTED_STAGES: frozenset[str] = frozenset({"实施", "implemented"})
_WEEKEND_WEEKDAY: int = 5


@dataclass(frozen=True, slots=True)
class SleeveTargetLoadRequest:
    """Parameters and ports for loading or auto-generating PIT sleeve targets."""

    strategy_ids: tuple[str, ...]
    rebalance_sync_mode: RebalanceSyncMode
    start_date: date
    cutoff: date
    effective_as_of: date
    signal_store: EodSignalStorePort
    strategy_store: StrategySpecStorePort
    strategy_v3: StrategyService
    reference_store: ReferenceReaderPort


@dataclass(frozen=True, slots=True)
class LoadedSleeveTargets:
    """PIT sleeve targets, discovered instruments, and signal provenance."""

    sleeve_targets_by_date: dict[str, dict[str, dict[int, float]]]
    instrument_ids: set[int]
    signal_source: JointSignalSource


@dataclass(frozen=True, slots=True)
class LoadedMarketContext:
    """Unadjusted real-price bars, mark prices, and resolved microstructures."""

    bars_by_date: dict[str, dict[int, JointBarQuote]]
    prices_by_date: dict[str, dict[int, float]]
    microstructures: dict[int, InstrumentMicrostructure]


def _resolve_unified_rebalance_dates(
    *,
    specs: Mapping[str, StrategySpec],
    reference_store: ReferenceReaderPort,
    start_date: date,
    cutoff: date,
) -> frozenset[str] | None:
    if not specs:
        return None
    fastest_freq: Literal["daily", "weekly", "monthly"] = "monthly"
    best_rank = 99
    for spec in specs.values():
        freq = spec.allocation.rebalance_freq
        rank = _FREQ_RANK.get(freq, 2)
        if rank < best_rank:
            best_rank = rank
            fastest_freq = freq

    open_days: list[str] = []
    open_fn = getattr(reference_store, "open_trading_dates", None)
    if callable(open_fn):
        raw = open_fn(start_date, cutoff)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            open_days = [
                d.isoformat() if isinstance(d, date) else str(d)[:10] for d in raw
            ]
    if not open_days:
        cur = start_date
        while cur <= cutoff:
            if cur.weekday() < _WEEKEND_WEEKDAY:
                open_days.append(cur.isoformat())
            cur += timedelta(days=1)
    if not open_days:
        return None
    dates_tuple = tuple(open_days)
    mask = select_rebalance_mask(dates_tuple, fastest_freq)
    return frozenset(
        d for d, flag in zip(dates_tuple, mask.tolist(), strict=True) if flag
    )


def _collect_persisted_targets(
    req: SleeveTargetLoadRequest,
) -> tuple[dict[str, dict[str, dict[int, float]]], set[int], set[str]]:
    sleeve_targets: dict[str, dict[str, dict[int, float]]] = {}
    instrument_ids: set[int] = set()
    persisted_sids: set[str] = set()
    for sid in req.strategy_ids:
        pkgs = req.signal_store.list_for_strategy_range(
            sid,
            start_date=req.start_date,
            end_date=req.cutoff,
        )
        for pkg in pkgs:
            if pkg.signal_date > req.cutoff:
                continue
            intended = getattr(pkg, "intended_trade_date", None)
            exec_date = intended if isinstance(intended, date) else pkg.signal_date
            if exec_date > req.cutoff or exec_date < req.start_date:
                continue
            by_iid = {
                int(item.instrument_id): float(item.target_weight)
                for item in pkg.items
                if item.target_weight > 0.0
            }
            instrument_ids.update(by_iid.keys())
            sleeve_targets.setdefault(exec_date.isoformat(), {})[sid] = by_iid
            persisted_sids.add(sid)
    return sleeve_targets, instrument_ids, persisted_sids


def _generate_missing_targets(
    req: SleeveTargetLoadRequest,
    *,
    missing_sids: tuple[str, ...],
    sleeve_targets: dict[str, dict[str, dict[int, float]]],
    instrument_ids: set[int],
) -> set[str]:
    specs: dict[str, StrategySpec] = {}
    for sid in req.strategy_ids:
        spec = req.strategy_store.get_active(sid) or req.strategy_store.get(sid)
        if isinstance(spec, StrategySpec):
            specs[sid] = spec
    unified_dates = (
        _resolve_unified_rebalance_dates(
            specs=specs,
            reference_store=req.reference_store,
            start_date=req.start_date,
            cutoff=req.cutoff,
        )
        if req.rebalance_sync_mode == "unified"
        else None
    )
    generated_sids: set[str] = set()
    for sid in missing_sids:
        spec = specs.get(sid)
        if spec is None:
            continue
        try:
            generated = req.strategy_v3.generate_pit_target_weights(
                sid,
                start_date=req.start_date,
                end_date=req.cutoff,
                as_of_date=req.effective_as_of,
                version=spec.version,
                rebalance_dates_override=unified_dates,
            )
        except (AppCommandError, AppNotFoundError, AppValidationError):
            continue
        if not isinstance(generated, Mapping) or not generated:
            continue
        generated_sids.add(sid)
        for d_iso, by_iid in generated.items():
            if not isinstance(by_iid, Mapping):
                continue
            cleaned = {
                int(iid): float(w)
                for iid, w in by_iid.items()
                if math.isfinite(float(w)) and float(w) > 0.0
            }
            instrument_ids.update(cleaned.keys())
            sleeve_targets.setdefault(str(d_iso), {})[sid] = cleaned
    return generated_sids


def collect_or_generate_sleeve_targets(
    req: SleeveTargetLoadRequest,
) -> LoadedSleeveTargets:
    """Load persisted EOD signal packages, auto-generating PIT targets if absent."""
    sleeve_targets, instrument_ids, persisted_sids = _collect_persisted_targets(req)
    missing_sids = tuple(sid for sid in req.strategy_ids if sid not in persisted_sids)
    generated_sids = (
        _generate_missing_targets(
            req,
            missing_sids=missing_sids,
            sleeve_targets=sleeve_targets,
            instrument_ids=instrument_ids,
        )
        if missing_sids
        else set()
    )

    if generated_sids and persisted_sids:
        source: JointSignalSource = "hybrid"
    elif generated_sids:
        source = "pit_generated"
    else:
        source = "persisted_packages"

    return LoadedSleeveTargets(
        sleeve_targets_by_date=sleeve_targets,
        instrument_ids=instrument_ids,
        signal_source=source,
    )


def load_causal_warmup_returns(
    *,
    strategy_ids: tuple[str, ...],
    start_date: date,
    lookback_days: int,
    strategy_store: StrategySpecStorePort,
    strategy_v3: StrategyService,
) -> dict[str, dict[str, float]]:
    """Load strictly causal pre-window daily returns (< start_date) for weighting."""
    warmup_end = start_date - timedelta(days=1)
    warmup_start = warmup_end - timedelta(days=max(45, int(lookback_days * 1.9) + 20))
    out: dict[str, dict[str, float]] = {}
    for sid in strategy_ids:
        spec = strategy_store.get_active(sid) or strategy_store.get(sid)
        if not isinstance(spec, StrategySpec):
            continue
        try:
            screen = strategy_v3.run_fast_screen(
                sid,
                start_date=warmup_start,
                end_date=warmup_end,
                as_of_date=warmup_end,
                record_trial=False,
                version=spec.version,
            )
        except (AppCommandError, AppNotFoundError, AppValidationError):
            continue
        dates_seq = getattr(getattr(screen, "result", None), "dates", None)
        rets_seq = getattr(getattr(screen, "result", None), "daily_returns", None)
        if (
            isinstance(dates_seq, Sequence)
            and isinstance(rets_seq, Sequence)
            and len(dates_seq) == len(rets_seq)
        ):
            start_iso = start_date.isoformat()
            out[sid] = {
                str(d): float(r)
                for d, r in zip(dates_seq, rets_seq, strict=True)
                if str(d) < start_iso and math.isfinite(float(r))
            }
    return out


def _opt_float(val: object) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    return None


def _micro_from_reference(
    iid: int,
    *,
    inferred_asset_class: AssetClassKind,
    reference_store: ReferenceReaderPort,
) -> InstrumentMicrostructure:
    row = (
        reference_store.get_instrument(iid)
        if hasattr(reference_store, "get_instrument")
        else None
    )
    if isinstance(row, InstrumentMasterRow):
        return resolve_instrument_microstructure(
            asset_class=row.asset_class,
            board=row.board,
            ticker=row.ticker,
            exchange=row.exchange,
            etf_category=row.etf_category,
            settlement_days=row.settlement_cycle,
        )
    return resolve_instrument_microstructure(
        asset_class=inferred_asset_class,
        board="na" if inferred_asset_class == "etf" else "main",
    )


def load_unadjusted_bars_and_microstructures(
    *,
    instrument_ids: set[int],
    clock: QueryClock,
    start_date: date,
    cutoff: date,
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
) -> LoadedMarketContext:
    """Load strictly unadjusted real-price OHLC, limits, suspension & microstructure."""
    bars_by_date: dict[str, dict[int, JointBarQuote]] = {}
    prices_by_date: dict[str, dict[int, float]] = {}
    inferred_class: dict[int, AssetClassKind] = {}
    if not instrument_ids:
        return LoadedMarketContext(
            bars_by_date=bars_by_date,
            prices_by_date=prices_by_date,
            microstructures={},
        )

    iid_list = sorted(instrument_ids)
    for dataset_key, default_cls in (
        ("eq_bar_daily", cast(AssetClassKind, "stock")),
        ("etf_bar_daily", cast(AssetClassKind, "etf")),
    ):
        px_df = lake_query.query(
            dataset_key,
            clock=clock,
            start_date=start_date,
            end_date=cutoff,
            instrument_ids=iid_list,
        )
        if not isinstance(px_df, pl.DataFrame) or px_df.is_empty():
            continue
        for row in px_df.iter_rows(named=True):
            td = row.get("trade_date")
            close_raw = _opt_float(row.get("close"))
            iid_raw = row.get("instrument_id")
            if td is None or close_raw is None or close_raw <= 0.0 or iid_raw is None:
                continue
            iid = int(iid_raw)
            inferred_class.setdefault(iid, default_cls)
            open_raw = _opt_float(row.get("open"))
            exec_open = (
                open_raw if open_raw is not None and open_raw > 0.0 else close_raw
            )
            iso = td.isoformat() if isinstance(td, date) else str(td)[:10]
            bars_by_date.setdefault(iso, {})[iid] = JointBarQuote(
                open=exec_open,
                close=close_raw,
                up_limit=_opt_float(row.get("up_limit")),
                down_limit=_opt_float(row.get("down_limit")),
                is_suspended=bool(row.get("is_suspended") or False),
            )
            prices_by_date.setdefault(iso, {})[iid] = close_raw

    microstructures = {
        iid: _micro_from_reference(
            iid,
            inferred_asset_class=inferred_class.get(iid, "stock"),
            reference_store=reference_store,
        )
        for iid in iid_list
    }
    return LoadedMarketContext(
        bars_by_date=bars_by_date,
        prices_by_date=prices_by_date,
        microstructures=microstructures,
    )


def _parse_corporate_action_row(
    row: Mapping[str, object],
    *,
    asset_cls: Literal["stock", "etf"],
    start_date: date,
    cutoff: date,
) -> JointCorporateAction | None:
    if bool(row.get("is_cancelled") or False):
        return None
    stage_raw = row.get("stage")
    if stage_raw is not None and str(stage_raw).strip() not in _IMPLEMENTED_STAGES:
        return None
    ex_raw = row.get("ex_date")
    iid_raw = row.get("instrument_id")
    if ex_raw is None or iid_raw is None:
        return None
    ex_d = ex_raw if isinstance(ex_raw, date) else date.fromisoformat(str(ex_raw)[:10])
    if ex_d < start_date or ex_d > cutoff:
        return None
    if asset_cls == "stock":
        cash_div = _opt_float(row.get("cash_div_per_share_pretax")) or 0.0
        stk_div = _opt_float(row.get("stock_div_per_share"))
        if stk_div is None or stk_div <= 0.0:
            bonus = _opt_float(row.get("bonus_share_ratio")) or 0.0
            transfer = _opt_float(row.get("transfer_share_ratio")) or 0.0
            share_ratio = bonus + transfer
        else:
            share_ratio = stk_div
    else:
        cash_div = _opt_float(row.get("cash_div_per_unit")) or 0.0
        share_ratio = 0.0
    if cash_div <= 0.0 and share_ratio <= 0.0:
        return None
    return JointCorporateAction(
        instrument_id=int(cast(int, iid_raw)),
        ex_date=ex_d.isoformat(),
        cash_div_per_share=cash_div,
        share_ratio=share_ratio,
        asset_class=asset_cls,
    )


def load_active_corporate_actions(
    *,
    instrument_ids: set[int],
    clock: QueryClock,
    start_date: date,
    cutoff: date,
    lake_query: LakeQueryService,
) -> dict[str, list[JointCorporateAction]]:
    """Load PIT-active implemented dividends & splits via ``query_active_events``."""
    out: dict[str, list[JointCorporateAction]] = {}
    if not instrument_ids or not hasattr(lake_query, "query_active_events"):
        return out
    iid_list = sorted(instrument_ids)

    for dataset_key, asset_cls in (
        ("corp_dividend_events", cast(Literal["stock", "etf"], "stock")),
        ("etf_dividend_events", cast(Literal["stock", "etf"], "etf")),
    ):
        try:
            events_df = lake_query.query_active_events(
                dataset_key,
                clock=clock,
                instrument_ids=iid_list,
            )
        except (FileNotFoundError, KeyError, LookupError):
            continue
        if not isinstance(events_df, pl.DataFrame) or events_df.is_empty():
            continue
        for row in events_df.iter_rows(named=True):
            action = _parse_corporate_action_row(
                row, asset_cls=asset_cls, start_date=start_date, cutoff=cutoff
            )
            if action is not None:
                out.setdefault(action.ex_date, []).append(action)
    return out


def resolve_futures_hedge_config(
    *,
    product: FuturesHedgeProduct,
    target_beta: float,
    margin_ratio_override: float | None,
    reference_store: ReferenceReaderPort,
) -> tuple[FuturesHedgeConfig, int | None]:
    """Build ``FuturesHedgeConfig`` from ``reference.futures_product`` metadata."""
    prod_row = (
        reference_store.get_futures_product(product)
        if hasattr(reference_store, "get_futures_product")
        else None
    )
    if isinstance(prod_row, FuturesProductRow):
        margin_ratio = (
            float(margin_ratio_override)
            if margin_ratio_override is not None
            else float(prod_row.default_margin_ratio)
        )
        return (
            FuturesHedgeConfig(
                product=product,
                target_beta=target_beta,
                margin_ratio=margin_ratio,
                contract_multiplier=float(prod_row.contract_multiplier),
            ),
            int(prod_row.instrument_id),
        )
    return (
        FuturesHedgeConfig(
            product=product,
            target_beta=target_beta,
            margin_ratio=(
                float(margin_ratio_override)
                if margin_ratio_override is not None
                else 0.15
            ),
        ),
        None,
    )


def build_futures_bar_point(
    row: Mapping[str, object],
    *,
    iso: str,
    contract_code: str,
) -> FuturesBarPoint | None:
    """Parse one ``fut_index_basis_daily`` row into a ``FuturesBarPoint``."""
    f_close = _opt_float(row.get("futures_close"))
    s_close = _opt_float(row.get("spot_close"))
    if f_close is None or s_close is None or f_close <= 0.0 or s_close <= 0.0:
        return None
    return FuturesBarPoint(
        trade_date=iso,
        contract_code=contract_code,
        futures_close=f_close,
        spot_close=s_close,
        annualized_basis_rate=_opt_float(row.get("annualized_basis_rate")) or 0.0,
        futures_settle=_opt_float(row.get("futures_settle")),
        pre_settle=_opt_float(row.get("pre_settle")),
        basis=_opt_float(row.get("basis")),
        is_roll_day=bool(row.get("is_roll_day") or False),
    )
