"""
Multi-strategy joint-pool netting engine & pure helpers.

Owns rebalance-frequency carry-forward, cross-strategy weight netting,
bound-Paper capital resolution, and HFQ proxy return estimation for active
``StrategyPortfolio`` objects.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Final, Literal

import numpy as np
import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market import adjusted_closes
from ditto_data.services.lake_market_lookup import (
    load_close_prices_on,
    load_industry_map,
)
from ditto_data.services.market_types import AdjType
from ditto_features.panel.panel_builder import FactorPanelBuilder, PanelBuildRequest
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import logger
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_portfolio.strategy_portfolio_netting import (
    StrategyPortfolioNettingResult,
    compute_strategy_member_weights,
    net_strategy_targets,
)
from ditto_strategy.specs.portfolio_store import StrategyPortfolio
from ditto_strategy.specs.store import EodSignalItem, EodSignalPackage

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.eod_signal_overlays import (
    package_id,
    require_signal_reference_price,
    signal_id,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    Wave2AutomationStores,
    next_session_date,
)

__all__ = [
    "NettedPortfolioPackageRequest",
    "PortfolioNettingCoordinator",
    "build_netted_portfolio_package",
    "carry_forward_signal_package",
    "is_strategy_rebalance_due",
]

_BIWEEKLY_DAYS: Final[int] = 10
_EPS: Final[float] = 1e-12
_WEIGHT_DELTA_TOL: Final[float] = 1e-6


@dataclass(frozen=True, slots=True)
class _CarriedTargets(EodSignalPackage):
    """A non-rebalance target has no fresh market evidence of its own."""

    current: EodSignalPackage | None = None


@dataclass(frozen=True, slots=True)
class NettedPortfolioPackageRequest:
    """Bundled inputs for assembling a cross-strategy netted EodSignalPackage."""

    portfolio: StrategyPortfolio
    member_weights: dict[str, float]
    member_packages: dict[str, EodSignalPackage]
    prior_packages: dict[str, EodSignalPackage | None]
    signal_date: date
    intended_trade_date: date
    now: datetime
    inst_meta: dict[int, InstrumentMasterRow]
    industry_map: dict[int, str]
    total_capital_cny: float = 1_000_000.0


def _project_strategy_proxy_returns(
    *,
    strategy_ids: tuple[str, ...],
    weights_by_strat: dict[str, dict[int, float]],
    pivoted: pl.DataFrame,
) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for sid in strategy_ids:
        w_map = weights_by_strat.get(sid)
        if not w_map:
            out[sid] = []
            continue
        acc = np.zeros(pivoted.height, dtype=np.float64)
        for iid, weight in w_map.items():
            col_name = str(iid)
            if col_name in pivoted.columns:
                col_vals = (
                    pivoted[col_name]
                    .cast(pl.Float64, strict=False)
                    .fill_null(0.0)
                    .to_numpy()
                )
                acc += weight * col_vals
        out[sid] = [float(x) for x in acc.tolist()]
    return out


def _require_member_bars(pkg: EodSignalPackage) -> None:
    # The kill switch can append its own reason to the generator's original note.
    reason = pkg.regime_note.partition(";")[0].strip()
    if reason in {"empty_panel", "no_bars_on_signal_date"}:
        raise AppProcessError(
            f"{pkg.signal_date} 策略 {pkg.strategy_id} 缺少当日行情。"
        )


def _extract_netting_weight_maps(
    req: NettedPortfolioPackageRequest,
) -> tuple[
    dict[str, dict[int, float]],
    dict[str, dict[int, float]],
    dict[int, list[EodSignalItem]],
    dict[int, float],
]:
    strategy_targets: dict[str, dict[int, float]] = {}
    strategy_currents: dict[str, dict[int, float]] = {}
    quotes: dict[int, list[EodSignalItem]] = {}
    weighted_scores: dict[int, float] = {}

    for sid, w_s in req.member_weights.items():
        pkg = req.member_packages.get(sid)
        tgt: dict[int, float] = {}
        if pkg is not None:
            current = pkg.current if isinstance(pkg, _CarriedTargets) else pkg
            if pkg.signal_date != req.signal_date or (
                current is not None and current.signal_date != req.signal_date
            ):
                raise AppProcessError(
                    f"策略 {sid} 的信号日与组合 {req.signal_date} 不一致。"
                )
            if current is not None:
                _require_member_bars(current)
                for item in current.items:
                    quotes.setdefault(item.instrument_id, []).append(item)
            for item in pkg.items:
                if item.target_weight > 0.0:
                    tgt[item.instrument_id] = item.target_weight
                    weighted_scores[item.instrument_id] = (
                        weighted_scores.get(item.instrument_id, 0.0) + w_s * item.score
                    )
        strategy_targets[sid] = tgt

        prior = req.prior_packages.get(sid)
        cur: dict[int, float] = {}
        if prior is not None:
            _require_member_bars(prior)
            for item in prior.items:
                if item.target_weight > 0.0:
                    cur[item.instrument_id] = item.target_weight
        strategy_currents[sid] = cur
    return strategy_targets, strategy_currents, quotes, weighted_scores


def _netted_direction(
    target_net_weight: float, net_delta_weight: float
) -> Literal["buy", "sell", "hold"]:
    if target_net_weight <= _EPS or net_delta_weight < -_WEIGHT_DELTA_TOL:
        return "sell"
    if net_delta_weight > _WEIGHT_DELTA_TOL:
        return "buy"
    return "hold"


def is_strategy_rebalance_due(
    rebalance_freq: str,
    *,
    signal_date: date,
    prior_signal_date: date | None,
) -> bool:
    """Return True when a member strategy is due to rebalance on ``signal_date``."""
    if prior_signal_date is None or rebalance_freq == "daily":
        return True
    if rebalance_freq == "weekly":
        return signal_date.isocalendar()[:2] != prior_signal_date.isocalendar()[:2]
    if rebalance_freq == "biweekly":
        return (signal_date - prior_signal_date).days >= _BIWEEKLY_DAYS
    if rebalance_freq == "monthly":
        return (signal_date.year, signal_date.month) != (
            prior_signal_date.year,
            prior_signal_date.month,
        )
    return True


def carry_forward_signal_package(
    prior_pkg: EodSignalPackage,
    *,
    signal_date: date,
    intended_trade_date: date,
    now: datetime,
    current: EodSignalPackage | None = None,
) -> EodSignalPackage:
    """Hold prior weights unchanged on non-rebalance days (independent sync)."""
    held_items = tuple(
        replace(
            item,
            signal_id=signal_id(
                prior_pkg.strategy_id,
                prior_pkg.strategy_version,
                signal_date,
                item.instrument_id,
                "hold",
            ),
            direction="hold",
        )
        for item in prior_pkg.items
        if item.target_weight > _EPS
    )
    return _CarriedTargets(
        current=current,
        package_id=package_id(
            prior_pkg.strategy_id, prior_pkg.strategy_version, signal_date
        ),
        strategy_id=prior_pkg.strategy_id,
        strategy_version=prior_pkg.strategy_version,
        strategy_name=prior_pkg.strategy_name,
        signal_date=signal_date,
        intended_trade_date=intended_trade_date,
        spec_hash=prior_pkg.spec_hash,
        created_at=now,
        items=held_items,
        regime_active=prior_pkg.regime_active,
        regime_note="carried_forward_independent_sync",
    )


def _load_missing_quotes(
    req: NettedPortfolioPackageRequest,
    quotes: dict[int, list[EodSignalItem]],
    panel_builder: FactorPanelBuilder,
) -> None:
    """Refresh held names absent from today's member signals in bounded batches."""
    missing = {
        item.instrument_id: item
        for sid in req.member_weights
        if sid in req.member_packages
        if (prior := req.prior_packages.get(sid)) is not None
        for item in prior.items
        if item.target_weight > _EPS and item.instrument_id not in quotes
    }
    if not missing:
        return
    day = req.signal_date
    for asset in ("stock", "etf"):
        ids = tuple(
            iid
            for iid in sorted(missing)
            if (meta := req.inst_meta.get(iid)) is None or meta.asset_class == asset
        )
        if not ids:
            continue
        degraded: list[str] = []
        panel = panel_builder.build_panel(
            PanelBuildRequest(
                clock=QueryClock.post_close(day),
                start_date=day,
                end_date=day,
                asset_class=asset,
                instrument_ids=ids,
                mask_config=TradableMaskConfig(exclude_recent_unlock_30d=True),
                degraded_datasets_out=degraded,
            )
        )
        if panel.is_empty():
            continue
        bars = panel.filter(pl.col("trade_date") == day)
        if bars.is_empty():
            continue
        if degraded:
            raise AppProcessError(
                f"{day} 组合持仓风险数据未就绪。请核对 {', '.join(degraded)}。"
            )
        for row in bars.iter_rows(named=True):
            iid = int(row["instrument_id"])
            quotes.setdefault(iid, []).append(
                replace(
                    missing[iid],
                    reference_price=require_signal_reference_price(
                        row.get("close"),
                        instrument_id=iid,
                        signal_date=day,
                    ),
                    is_one_word_limit=bool(row.get("is_one_word_limit")),
                    is_suspended=bool(row.get("is_suspended"))
                    or row.get("volume") == 0,
                    has_recent_unlock_30d=bool(row.get("has_recent_unlock_30d")),
                )
            )


def _portfolio_signal_id(portfolio: StrategyPortfolio) -> str:
    return f"portfolio:{portfolio.portfolio_id}"


def build_netted_portfolio_package(
    req: NettedPortfolioPackageRequest,
    *,
    panel_builder: FactorPanelBuilder | None = None,
) -> tuple[EodSignalPackage, StrategyPortfolioNettingResult]:
    """Assemble a unified cross-strategy netted EodSignalPackage for a portfolio."""
    strategy_targets, strategy_currents, quotes, weighted_scores = (
        _extract_netting_weight_maps(req)
    )
    if panel_builder is not None:
        _load_missing_quotes(req, quotes, panel_builder)
    netting = net_strategy_targets(
        member_weights=req.member_weights,
        strategy_target_weights=strategy_targets,
        strategy_current_weights=strategy_currents,
        total_capital_cny=req.total_capital_cny,
    )

    synthetic_sid = _portfolio_signal_id(req.portfolio)
    ranked_iids = sorted(
        (d.instrument_id for d in netting.symbol_details if d.target_net_weight > _EPS),
        key=lambda iid: (-netting.net_target_weights.get(iid, 0.0), iid),
    )
    rank_map = {iid: idx + 1 for idx, iid in enumerate(ranked_iids)}

    items: list[EodSignalItem] = []
    for detail in netting.symbol_details:
        iid = detail.instrument_id
        if detail.target_net_weight <= _EPS and detail.current_net_weight <= _EPS:
            continue
        direction = _netted_direction(detail.target_net_weight, detail.net_delta_weight)
        samples = quotes.get(iid, [])
        sample = samples[0] if samples else None
        price = require_signal_reference_price(
            sample.reference_price if sample is not None else None,
            instrument_id=iid,
            signal_date=req.signal_date,
        )
        if any(
            require_signal_reference_price(
                item.reference_price, instrument_id=iid, signal_date=req.signal_date
            )
            != price
            for item in samples[1:]
        ):
            raise AppProcessError(
                f"{req.signal_date} 标的 {iid} 当日参考价冲突。已停止生成信号包。",
                details={
                    "instrument_id": iid,
                    "signal_date": req.signal_date.isoformat(),
                },
            )
        meta = req.inst_meta.get(iid)
        ts_code = (
            sample.ticker
            if sample is not None
            else (meta.vendor_code if meta is not None else f"{iid:06d}")
        )
        name = (
            sample.name
            if sample is not None
            else (meta.name if meta is not None else f"Instrument-{iid}")
        )
        industry = (
            sample.industry
            if sample is not None and sample.industry
            else req.industry_map.get(iid, "Unclassified")
        )
        items.append(
            EodSignalItem(
                signal_id=signal_id(synthetic_sid, 1, req.signal_date, iid, direction),
                instrument_id=iid,
                ticker=ts_code,
                name=name,
                direction=direction,
                target_weight=round(detail.target_net_weight, 6),
                score=round(weighted_scores.get(iid, 0.0), 6),
                rank=rank_map.get(iid, 9999),
                reference_price=price,
                is_one_word_limit=any(s.is_one_word_limit for s in samples),
                is_suspended=any(s.is_suspended for s in samples),
                has_recent_unlock_30d=any(s.has_recent_unlock_30d for s in samples),
                industry=industry,
            )
        )

    pkg = EodSignalPackage(
        package_id=package_id(synthetic_sid, 1, req.signal_date),
        strategy_id=synthetic_sid,
        strategy_version=1,
        strategy_name=req.portfolio.name,
        signal_date=req.signal_date,
        intended_trade_date=req.intended_trade_date,
        spec_hash=(
            f"strategy-portfolio:{req.portfolio.portfolio_id}:"
            f"{req.portfolio.weighting_mode}"
        ),
        created_at=req.now,
        items=tuple(items),
        regime_active=True,
        regime_note=(
            f"netted_portfolio|gross={netting.gross_turnover:.4f}"
            f"|net={netting.net_turnover:.4f}"
            f"|saved_cny={netting.netting_saved_cny:.2f}"
            f"|saved_cost_cny={netting.netting_saved_cost_cny:.2f}"
        ),
    )
    return pkg, netting


class PortfolioNettingCoordinator:
    """Computes and persists cross-strategy netted EOD packages at ``clock``."""

    def __init__(
        self,
        *,
        stores: Wave2AutomationStores,
        lake_query: LakeQueryService,
        panel_builder: FactorPanelBuilder,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._strategy_store = stores.strategy_store
        self._signal_store = stores.signal_store
        self._reference_store = stores.reference_store
        self._paper_store = stores.paper_store
        self._account_journal = stores.account_journal
        self._portfolio_store = stores.portfolio_store
        self._member_returns_loader = stores.member_returns_loader
        self._lake_query = lake_query
        self._panel_builder = panel_builder
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._rebuilder = AccountLedgerRebuilder()

    def pending_portfolio_ids(
        self, emitted: frozenset[str], ready: frozenset[str]
    ) -> frozenset[str]:
        """Only schedule missing portfolios whose enabled members pass today's gate."""
        if self._portfolio_store is None:
            return frozenset()
        return frozenset(
            portfolio.portfolio_id
            for portfolio in self._portfolio_store.list_all(status="active")
            if _portfolio_signal_id(portfolio) not in emitted
            and all(m.strategy_id in ready for m in portfolio.enabled_members)
        )

    def _packages_for_netting(
        self,
        target_date: date,
        current: dict[str, EodSignalPackage],
        *,
        is_partial_emission: bool,
    ) -> dict[str, EodSignalPackage]:
        if not is_partial_emission:
            return current
        # Earlier batches may already have published some members for this day.
        packages = dict(current)
        for existing in self._signal_store.list_by_date(target_date):
            packages.setdefault(existing.strategy_id, existing)
        return packages

    def _verify_recovered_members(
        self,
        member_ids: tuple[str, ...],
        recovered: dict[str, EodSignalPackage],
        intended_date: date,
    ) -> None:
        """A committed ID alone cannot authorize a new netting after a restart."""
        for sid in member_ids:
            package = recovered.get(sid)
            if package is None:
                continue
            active = self._strategy_store.get_active(sid)
            if (
                active is None
                or package.strategy_version != active.version
                or package.spec_hash != active.spec_hash
                or package.intended_trade_date != intended_date
            ):
                raise AppProcessError(
                    f"成员信号 {sid} 与当前策略版本或执行日不一致。请核对原发包记录。"
                )

    def generate_active_portfolio_packages(
        self,
        *,
        clock: QueryClock,
        pkg_by_strategy: dict[str, EodSignalPackage],
        degraded_datasets: tuple[str, ...] = (),
        data_provenance: tuple[tuple[str, str], ...] = (),
        is_partial_emission: bool = False,
        only_portfolio_ids: frozenset[str] | None = None,
    ) -> tuple[EodSignalPackage, ...]:
        """Generate & persist netted packages for all Active strategy portfolios."""
        if self._portfolio_store is None or only_portfolio_ids == frozenset():
            return ()
        target_date = clock.as_of_date
        if clock != QueryClock.post_close(target_date):
            raise AppProcessError("组合收盘信号只能使用盘后业务时钟。")
        portfolios = self._portfolio_store.list_all(status="active")
        if not portfolios:
            return ()
        hydrated_pkgs = self._packages_for_netting(
            target_date, pkg_by_strategy, is_partial_emission=is_partial_emission
        )
        recovered = {
            sid: pkg for sid, pkg in hydrated_pkgs.items() if sid not in pkg_by_strategy
        }
        intended_date = next_session_date(self._reference_store, target_date)
        now = self._clock_fn()
        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, clock)
        netted_packages: list[EodSignalPackage] = []
        first_block: AppProcessError | None = None
        for portfolio in portfolios:
            if (
                only_portfolio_ids is not None
                and portfolio.portfolio_id not in only_portfolio_ids
            ):
                continue
            enabled_sids = tuple(m.strategy_id for m in portfolio.enabled_members)
            if is_partial_emission and not all(
                sid in hydrated_pkgs for sid in enabled_sids
            ):
                logger.info(
                    "Deferring netted portfolio until all members emit",
                    event="wave2_netted_portfolio_deferred",
                    portfolio_id=portfolio.portfolio_id,
                    target_date=target_date.isoformat(),
                )
                continue
            try:
                self._verify_recovered_members(enabled_sids, recovered, intended_date)
                member_pkgs, prior_pkgs = self._collect_portfolio_member_packages(
                    portfolio=portfolio,
                    enabled_sids=enabled_sids,
                    target_date=target_date,
                    intended_date=intended_date,
                    now=now,
                    pkg_by_strategy=hydrated_pkgs,
                )
                if not member_pkgs:
                    continue
                fixed_map = {
                    m.strategy_id: float(m.fixed_weight)
                    for m in portfolio.enabled_members
                    if m.fixed_weight is not None
                }
                return_series = (
                    self.estimate_member_return_series(enabled_sids, clock=clock)
                    if portfolio.weighting_mode != "fixed"
                    else None
                )
                member_weights = compute_strategy_member_weights(
                    enabled_sids,
                    weighting_mode=portfolio.weighting_mode,
                    fixed_weights=fixed_map if fixed_map else None,
                    return_series=return_series,
                )
                total_capital_cny = self._resolve_portfolio_capital_cny(
                    enabled_sids, clock=clock
                )
                netted_pkg, _ = build_netted_portfolio_package(
                    NettedPortfolioPackageRequest(
                        portfolio=portfolio,
                        member_weights=member_weights,
                        member_packages=member_pkgs,
                        prior_packages=prior_pkgs,
                        signal_date=target_date,
                        intended_trade_date=intended_date,
                        now=now,
                        inst_meta=inst_meta,
                        industry_map=ind_map,
                        total_capital_cny=total_capital_cny,
                    ),
                    panel_builder=self._panel_builder,
                )
            except AppProcessError as exc:
                # Report the failure after processing independent portfolios.
                logger.warning(
                    "Portfolio signals blocked",
                    event="wave2_netted_portfolio_blocked",
                    portfolio_id=portfolio.portfolio_id,
                    target_date=target_date.isoformat(),
                )
                if first_block is None:
                    first_block = exc
                continue
            if degraded_datasets and netted_pkg.degraded_datasets != degraded_datasets:
                netted_pkg = replace(netted_pkg, degraded_datasets=degraded_datasets)
            if data_provenance and netted_pkg.data_provenance != data_provenance:
                netted_pkg = replace(netted_pkg, data_provenance=data_provenance)
            netted_packages.append(self._signal_store.save_package(netted_pkg))
        if first_block is not None:
            raise first_block
        return tuple(netted_packages)

    def estimate_member_return_series(
        self,
        strategy_ids: tuple[str, ...],
        *,
        clock: QueryClock,
        lookback_days: int = 60,
    ) -> dict[str, list[float]]:
        """Compute PIT-safe daily returns matching Track 1 portfolio analytics."""
        as_of_date = clock.as_of_date
        if self._member_returns_loader is not None:
            loaded = self._member_returns_loader(
                strategy_ids, as_of_date, lookback_days
            )
            if loaded and all(loaded.get(sid) for sid in strategy_ids):
                return loaded
        weights_by_strat: dict[str, dict[int, float]] = {}
        all_iids: set[int] = set()
        for sid in strategy_ids:
            pkg = self._signal_store.latest_for_strategy(sid, on_or_before=as_of_date)
            if pkg is None:
                continue
            w_map = {
                i.instrument_id: float(i.target_weight)
                for i in pkg.items
                if i.target_weight > 0.0
            }
            if w_map:
                weights_by_strat[sid] = w_map
                all_iids.update(w_map.keys())
        if not all_iids:
            return {}
        pivoted = self._load_pivoted_daily_returns(
            all_iids=sorted(all_iids),
            clock=clock,
            lookback_days=lookback_days,
        )
        if pivoted is None or pivoted.is_empty():
            return {}
        return _project_strategy_proxy_returns(
            strategy_ids=strategy_ids,
            weights_by_strat=weights_by_strat,
            pivoted=pivoted,
        )

    def _resolve_portfolio_capital_cny(
        self,
        enabled_sids: tuple[str, ...],
        *,
        clock: QueryClock,
    ) -> float:
        as_of_date = clock.as_of_date
        total_eq = 0.0
        for sid in enabled_sids:
            bindings = self._paper_store.list_auto_follow_bindings(
                enabled_only=True, strategy_id=sid
            )
            if not bindings:
                continue
            acct = self._account_journal.get_account(bindings[0].account_id)
            if acct is None:
                continue
            events = tuple(
                ev
                for ev in self._account_journal.list_events(acct.account_id)
                if ev.trade_date <= as_of_date.isoformat()
            )
            if not events:
                continue
            ref_store = self._lake_query.reference_store
            eff_day: date | None = None
            if ref_store is not None:
                try:
                    if clock.phase == "PRE_OPEN":
                        eff_day = ref_store.prev_trading_day(clock.as_of_date)
                    elif ref_store.is_trading_day(clock.as_of_date):
                        eff_day = clock.as_of_date
                    else:
                        eff_day = ref_store.prev_trading_day(clock.as_of_date)
                except LookupError:
                    eff_day = None
            close_prices = (
                load_close_prices_on(
                    self._lake_query,
                    QueryClock.post_close(eff_day),
                    lookback_days=0,
                )
                if eff_day is not None
                else {}
            )
            snap = self._rebuilder.rebuild(
                account=acct,
                events=events,
                as_of=as_of_date.isoformat(),
                valuation_prices=close_prices,
            )
            if snap.valuation_complete and float(snap.total_value) > _EPS:
                total_eq += float(snap.total_value)
        return total_eq if total_eq > _EPS else 1_000_000.0

    def _collect_portfolio_member_packages(
        self,
        *,
        portfolio: StrategyPortfolio,
        enabled_sids: tuple[str, ...],
        target_date: date,
        intended_date: date,
        now: datetime,
        pkg_by_strategy: dict[str, EodSignalPackage],
    ) -> tuple[dict[str, EodSignalPackage], dict[str, EodSignalPackage | None]]:
        member_pkgs: dict[str, EodSignalPackage] = {}
        prior_pkgs: dict[str, EodSignalPackage | None] = {}
        for sid in enabled_sids:
            prior_p = self._signal_store.latest_for_strategy(
                sid, on_or_before=target_date - timedelta(days=1)
            )
            prior_pkgs[sid] = prior_p
            cur_p = pkg_by_strategy.get(sid)
            if cur_p is None:
                existing = self._signal_store.list_by_date(target_date, strategy_id=sid)
                cur_p = existing[0] if existing else None
            if portfolio.rebalance_sync_mode == "independent" and prior_p is not None:
                spec = self._strategy_store.get_active(sid) or self._strategy_store.get(
                    sid
                )
                if spec is not None and not is_strategy_rebalance_due(
                    spec.allocation.rebalance_freq,
                    signal_date=target_date,
                    prior_signal_date=prior_p.signal_date,
                ):
                    member_pkgs[sid] = carry_forward_signal_package(
                        prior_p,
                        current=cur_p,
                        signal_date=target_date,
                        intended_trade_date=intended_date,
                        now=now,
                    )
                    continue
            if cur_p is not None:
                member_pkgs[sid] = cur_p
        return member_pkgs, prior_pkgs

    def _load_pivoted_daily_returns(
        self,
        *,
        all_iids: list[int],
        clock: QueryClock,
        lookback_days: int,
    ) -> pl.DataFrame | None:
        as_of_date = clock.as_of_date
        start_d = as_of_date - timedelta(days=int(lookback_days * 1.8) + 10)
        frames: list[pl.DataFrame] = []
        for dataset in ("eq_bar_daily", "etf_bar_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=start_d,
                end_date=as_of_date,
                instrument_ids=all_iids,
            )
            if df.is_empty() or "close" not in df.columns:
                continue
            adjusted, note = adjusted_closes(df, adj=AdjType.HFQ)
            if adjusted is None:
                logger.warning(
                    "Wave 2 member proxy returns unavailable",
                    event="wave2_proxy_returns_unavailable",
                    dataset=dataset,
                    note=note,
                )
                return None
            if note:
                logger.warning(
                    "Wave 2 member proxy returns degraded",
                    event="wave2_proxy_returns_note",
                    dataset=dataset,
                    note=note,
                )
            frames.append(adjusted.select("trade_date", "instrument_id", "close"))
        if not frames:
            return None
        combined = pl.concat(frames, how="vertical").sort(
            ["instrument_id", "trade_date"]
        )
        with_ret = combined.with_columns(
            (
                pl.col("close").cast(pl.Float64, strict=False)
                / pl.col("close")
                .cast(pl.Float64, strict=False)
                .shift(1)
                .over("instrument_id")
                - 1.0
            ).alias("ret")
        ).drop_nulls("ret")
        if with_ret.is_empty():
            return None
        return (
            with_ret.pivot(values="ret", index="trade_date", on="instrument_id")
            .sort("trade_date")
            .tail(lookback_days)
        )
