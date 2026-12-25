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
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.microstructure import (
    AssetClassKind,
    InstrumentMicrostructure,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock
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
_PRE_WINDOW_LOOKBACK_DAYS: int = 21
_DEFAULT_MAINT_RATIO: float = 0.10
_ISO_DATE_LEN: int = 10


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
    strategy_service: StrategyService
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
    fastest_spec: StrategySpec | None = None
    best_rank = 99
    for spec in specs.values():
        rank = _FREQ_RANK.get(spec.allocation.rebalance_freq, 2)
        if rank < best_rank:
            best_rank = rank
            fastest_spec = spec
    if fastest_spec is None:
        return None

    open_days: list[str] = []
    raw_days = reference_store.list_trading_days(start_date, cutoff)
    if isinstance(raw_days, Sequence) and not isinstance(raw_days, (str, bytes)):
        open_days = [
            d.isoformat() if isinstance(d, date) else str(d)[:10] for d in raw_days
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
    mask = select_rebalance_mask(
        dates_tuple,
        fastest_spec.allocation.rebalance_freq,
        interval_days=fastest_spec.allocation.rebalance_interval_days,
    )
    return frozenset(
        d for d, flag in zip(dates_tuple, mask.tolist(), strict=True) if flag
    )


def _resolve_pkg_exec_date(
    pkg: object,
    reference_store: ReferenceReaderPort,
) -> date | None:
    sig_date = getattr(pkg, "signal_date", None)
    if not isinstance(sig_date, date):
        return None
    intended = getattr(pkg, "intended_trade_date", None)
    if isinstance(intended, date):
        return intended
    try:
        nxt = reference_store.next_trading_day(sig_date)
        if isinstance(nxt, date):
            return nxt
    except LookupError:
        pass
    return sig_date


def _collect_persisted_targets(
    req: SleeveTargetLoadRequest,
) -> tuple[dict[str, dict[str, dict[int, float]]], set[int], set[str]]:
    sleeve_targets: dict[str, dict[str, dict[int, float]]] = {}
    instrument_ids: set[int] = set()
    persisted_sids: set[str] = set()
    query_start = req.start_date - timedelta(days=_PRE_WINDOW_LOOKBACK_DAYS)
    for sid in req.strategy_ids:
        pkgs = req.signal_store.list_for_strategy_range(
            sid,
            start_date=query_start,
            end_date=req.cutoff,
        )
        for pkg in pkgs:
            if pkg.signal_date > req.cutoff:
                continue
            exec_date = _resolve_pkg_exec_date(pkg, req.reference_store)
            if (
                exec_date is None
                or exec_date > req.cutoff
                or exec_date < req.start_date
            ):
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
            generated = req.strategy_service.generate_pit_target_weights(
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
    strategy_service: StrategyService,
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
            screen = strategy_service.run_fast_screen(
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


def _opt_date(val: object) -> date | None:
    if val is None:
        return None
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if len(s) >= _ISO_DATE_LEN:
        try:
            return date.fromisoformat(s[:_ISO_DATE_LEN])
        except ValueError:
            return None
    return None


def _micro_from_reference(
    iid: int,
    *,
    inferred_asset_class: AssetClassKind,
    reference_store: ReferenceReaderPort,
) -> InstrumentMicrostructure:
    row = reference_store.get_instrument(iid)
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
        _ingest_bar_frame(
            px_df,
            default_cls=default_cls,
            bars_by_date=bars_by_date,
            prices_by_date=prices_by_date,
            inferred_class=inferred_class,
        )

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


def _ingest_bar_frame(
    px_df: pl.DataFrame,
    *,
    default_cls: AssetClassKind,
    bars_by_date: dict[str, dict[int, JointBarQuote]],
    prices_by_date: dict[str, dict[int, float]],
    inferred_class: dict[int, AssetClassKind],
) -> None:
    for row in px_df.iter_rows(named=True):
        td = row.get("trade_date")
        iid_raw = row.get("instrument_id")
        if td is None or iid_raw is None:
            continue
        iid = int(iid_raw)
        is_susp = bool(row.get("is_suspended") or False)
        close_raw = _opt_float(row.get("close"))
        pre_close = _opt_float(row.get("pre_close"))
        iso = td.isoformat() if isinstance(td, date) else str(td)[:10]
        if is_susp:
            inferred_class.setdefault(iid, default_cls)
            mark_c = close_raw if close_raw and close_raw > 0.0 else (pre_close or 0.0)
            bars_by_date.setdefault(iso, {})[iid] = JointBarQuote(
                open=0.0, close=mark_c, is_suspended=True
            )
            if mark_c > 0.0:
                prices_by_date.setdefault(iso, {})[iid] = mark_c
            continue
        if close_raw is None or close_raw <= 0.0:
            continue
        inferred_class.setdefault(iid, default_cls)
        open_raw = _opt_float(row.get("open"))
        exec_open = open_raw if open_raw is not None and open_raw > 0.0 else close_raw
        bars_by_date.setdefault(iso, {})[iid] = JointBarQuote(
            open=exec_open,
            close=close_raw,
            up_limit=_opt_float(row.get("up_limit")),
            down_limit=_opt_float(row.get("down_limit")),
            is_suspended=False,
        )
        prices_by_date.setdefault(iso, {})[iid] = close_raw


def _extract_action_amounts(
    row: Mapping[str, object],
    *,
    asset_cls: Literal["stock", "etf"],
) -> tuple[float, float] | None:
    stage_raw = row.get("stage")
    stage_s = str(stage_raw).strip() if stage_raw is not None else ""
    if asset_cls == "stock":
        if stage_s not in _IMPLEMENTED_STAGES:
            return None
        cash_div = _opt_float(row.get("cash_div_per_share_pretax")) or 0.0
        stk_div = _opt_float(row.get("stock_div_per_share"))
        if stk_div is None or stk_div <= 0.0:
            bonus = _opt_float(row.get("bonus_share_ratio")) or 0.0
            transfer = _opt_float(row.get("transfer_share_ratio")) or 0.0
            share_ratio = bonus + transfer
        else:
            share_ratio = stk_div
    else:
        if stage_s and stage_s not in _IMPLEMENTED_STAGES:
            return None
        cash_div = _opt_float(row.get("cash_div_per_unit")) or 0.0
        share_ratio = 0.0
    if cash_div <= 0.0 and share_ratio <= 0.0:
        return None
    return cash_div, share_ratio


def _parse_corporate_action_row(
    row: Mapping[str, object],
    *,
    asset_cls: Literal["stock", "etf"],
    start_date: date,
    cutoff: date,
) -> tuple[tuple[int, str], tuple[date, JointCorporateAction | None]] | None:
    ex_d = _opt_date(row.get("ex_date"))
    iid_raw = row.get("instrument_id")
    avail_d = _opt_date(row.get("available_date"))
    sup_d = _opt_date(row.get("superseded_date"))
    if (
        ex_d is None
        or iid_raw is None
        or ex_d < start_date
        or ex_d > cutoff
        or (avail_d is not None and avail_d > ex_d)
        or (sup_d is not None and sup_d <= ex_d)
    ):
        return None

    version_d = avail_d or _opt_date(row.get("ann_date")) or date.min
    key = (int(cast(int, iid_raw)), ex_d.isoformat())
    if bool(row.get("is_cancelled") or False):
        return key, (version_d, None)

    amounts = _extract_action_amounts(row, asset_cls=asset_cls)
    if amounts is None:
        return None
    cash_div, share_ratio = amounts
    return key, (
        version_d,
        JointCorporateAction(
            instrument_id=key[0],
            ex_date=key[1],
            cash_div_per_share=cash_div,
            share_ratio=share_ratio,
            asset_class=asset_cls,
        ),
    )


def load_active_corporate_actions(
    *,
    instrument_ids: set[int],
    clock: QueryClock,
    start_date: date,
    cutoff: date,
    lake_query: LakeQueryService,
) -> dict[str, list[JointCorporateAction]]:
    """Load deduplicated PIT-active implemented dividends & splits."""
    if not instrument_ids:
        return {}
    iid_list = sorted(instrument_ids)
    # Deduplicate revisions per (instrument_id, ex_date) keeping latest active version
    latest_by_key: dict[tuple[int, str], tuple[date, JointCorporateAction | None]] = {}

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
            parsed = _parse_corporate_action_row(
                row, asset_cls=asset_cls, start_date=start_date, cutoff=cutoff
            )
            if parsed is None:
                continue
            key, (ver_d, action) = parsed
            prev = latest_by_key.get(key)
            if prev is None or ver_d >= prev[0]:
                latest_by_key[key] = (ver_d, action)

    out: dict[str, list[JointCorporateAction]] = {}
    for _, action in latest_by_key.values():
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
    prod_row = reference_store.get_futures_product(product)
    if isinstance(prod_row, FuturesProductRow):
        margin_ratio = (
            float(margin_ratio_override)
            if margin_ratio_override is not None
            else float(prod_row.default_margin_ratio)
        )
        maint_ratio = min(_DEFAULT_MAINT_RATIO, margin_ratio * (2.0 / 3.0))
        return (
            FuturesHedgeConfig(
                product=product,
                target_beta=target_beta,
                margin_ratio=margin_ratio,
                maintenance_margin_ratio=maint_ratio,
                contract_multiplier=float(prod_row.contract_multiplier),
            ),
            int(prod_row.instrument_id),
        )
    margin_ratio = (
        float(margin_ratio_override) if margin_ratio_override is not None else 0.15
    )
    maint_ratio = min(_DEFAULT_MAINT_RATIO, margin_ratio * (2.0 / 3.0))
    return (
        FuturesHedgeConfig(
            product=product,
            target_beta=target_beta,
            margin_ratio=margin_ratio,
            maintenance_margin_ratio=maint_ratio,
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


def _resolve_repo_instrument_ids(
    reference_store: ReferenceReaderPort,
) -> tuple[int | None, int | None]:
    preferred_iid: int | None = None
    fallback_iid: int | None = None
    repo_rows = reference_store.list_instruments(asset_class="repo")
    if isinstance(repo_rows, Sequence):
        for row in repo_rows:
            code = row.vendor_code.upper()
            if code == "204001.SH":
                preferred_iid = row.instrument_id
            elif code == "131810.SZ":
                fallback_iid = row.instrument_id
    return preferred_iid, fallback_iid


def _extract_repo_rates_from_frame(
    df: pl.DataFrame,
    *,
    preferred_iid: int | None,
    fallback_iid: int | None,
) -> dict[str, float]:
    primary: dict[str, float] = {}
    secondary: dict[str, float] = {}
    for row in df.iter_rows(named=True):
        td = row.get("trade_date")
        iid_raw = row.get("instrument_id")
        rate = _opt_float(row.get("weighted_avg_rate"))
        if rate is None:
            rate = _opt_float(row.get("close_rate"))
        if td is None or iid_raw is None or rate is None or rate < 0.0:
            continue
        iso = td.isoformat() if isinstance(td, date) else str(td)[:_ISO_DATE_LEN]
        iid = int(iid_raw)
        if preferred_iid is not None and iid == preferred_iid:
            primary[iso] = rate
        elif fallback_iid is not None and iid == fallback_iid:
            secondary[iso] = rate
    return {**secondary, **primary}


def load_exchange_repo_rates(
    *,
    clock: QueryClock,
    start_date: date,
    cutoff: date,
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
) -> dict[str, float]:
    """
    Load ``rate_exchange_repo_daily`` annualized rates (``0..1``) via aligned reader.

    Prefers SSE ``204001.SH`` (GC001) and falls back to SZSE ``131810.SZ`` (R-001)
    when GC001 is missing for a date. Returns ``{}`` when neither repo instrument
    is registered in ``reference.instrument`` (never widens to all instruments).
    """
    preferred_iid, fallback_iid = _resolve_repo_instrument_ids(reference_store)
    target_iids = [i for i in (preferred_iid, fallback_iid) if i is not None]
    effective_cutoff = min(cutoff, clock.as_of_date)
    window_start = start_date - timedelta(days=10)
    if not target_iids or effective_cutoff < window_start:
        return {}

    open_days = reference_store.list_trading_days(window_start, effective_cutoff)
    if not open_days:
        return {}

    spine_df = pl.DataFrame(
        {
            "instrument_id": [iid for iid in target_iids for _ in open_days],
            "trade_date": [td for _ in target_iids for td in open_days],
        },
        schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
    )
    decision_phase = (
        ClockPhase.PRE_OPEN if clock.phase == "PRE_OPEN" else ClockPhase.POST_CLOSE
    )
    spine = EvaluationSpine(frame=spine_df, decision_phase=decision_phase)

    try:
        df = lake_query.query_aligned(
            "rate_exchange_repo_daily",
            spine=spine,
            clock=clock,
            columns=("weighted_avg_rate", "close_rate"),
        )
    except (FileNotFoundError, KeyError, LookupError):
        return {}
    if not isinstance(df, pl.DataFrame) or df.is_empty():
        return {}

    return _extract_repo_rates_from_frame(
        df,
        preferred_iid=preferred_iid,
        fallback_iid=fallback_iid,
    )
