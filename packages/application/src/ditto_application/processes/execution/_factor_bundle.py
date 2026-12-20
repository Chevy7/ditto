"""Build PIT-aware strategy input bundles from compiled factor signals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date
from typing import Protocol

import polars as pl
from ditto_backtest.data_feed import DataFeed, ProviderBackedDataFeed
from ditto_backtest.steps import StepContext
from ditto_backtest.steps.input_bundle import build_input_bundle
from ditto_features.expression.contracts import CompiledDerivedExpression
from ditto_features.factor_signal_spec import factor_value_column
from ditto_kernel.identity import InstrumentId
from ditto_strategy.alpha.pipeline import StrategyInputBundle

from ditto_application.contracts.core import REGIME_DEFAULT_LOOKBACK
from ditto_application.exceptions import AppProcessError

__all__ = [
    "build_exposure_aware_bundle_builder",
    "build_factor_aware_bundle_builder",
    "build_factor_bundle",
    "build_prediction_aware_bundle_builder",
    "factor_history_days",
    "uses_observed_close_row",
]


def uses_observed_close_row(expression: CompiledDerivedExpression) -> bool:
    """A close-to-close return counts observations, excluding the decision row."""
    return expression.analysis.dependencies == (
        "market.close",
    ) and expression.analysis.operator_names == ("ts_pct_change",)


def factor_history_days(expressions: tuple[CompiledDerivedExpression, ...]) -> int:
    """Return the number of distinct observations needed at the decision cutoff."""
    return max(
        (
            expression.analysis.lookback + 1 if expression.analysis.lookback > 0 else 0
            for expression in expressions
        ),
        default=0,
    )


class _CompiledExpressionSet(Protocol):
    """Read-only compiled-expression surface consumed by the bundle builder."""

    @property
    def weights(self) -> tuple[float, ...]: ...

    @property
    def input_labels(self) -> tuple[str, ...]: ...

    @property
    def expressions(self) -> tuple[CompiledDerivedExpression, ...]: ...


class _FactorSignalComputer[CompiledT: _CompiledExpressionSet](Protocol):
    """Structural signal-computation seam that keeps this module cycle-free."""

    @property
    def observed_close_returns(self) -> bool: ...

    def compute_signals(
        self,
        df: pl.DataFrame,
        compiled: CompiledT,
    ) -> pl.DataFrame: ...


def build_exposure_aware_bundle_builder(
    *,
    data_feed: DataFeed,
    strategy_id: str,
    run_id: str,
) -> Callable[[StepContext], StrategyInputBundle]:
    """Build the default price signal bundle plus current PIT exposure sources."""

    def _build(ctx: StepContext) -> StrategyInputBundle:
        slice_ = ctx.slice_
        if slice_ is None:
            raise AppProcessError("slice_ required")
        return _exposure_aware_bundle(
            ctx,
            data_feed=data_feed,
            strategy_id=strategy_id,
            run_id=run_id,
        )

    return _build


def _exposure_aware_bundle(
    ctx: StepContext,
    *,
    data_feed: DataFeed,
    strategy_id: str,
    run_id: str,
) -> StrategyInputBundle:
    slice_ = ctx.slice_
    if slice_ is None:
        raise AppProcessError("slice_ required")
    bundle = build_input_bundle(
        ctx.time_context.trade_date,
        strategy_id,
        run_id,
        slice_.strategy_bars,
        getattr(slice_, "benchmark_close", None),
    )
    instrument_ids = list(slice_.strategy_bars)
    market_data = bundle.market_data.with_columns(
        pl.lit(ctx.time_context.trade_date).alias("trade_date"),
    )
    market_data = _enrich_with_fundamentals(
        market_data,
        data_feed=data_feed,
        instrument_ids=instrument_ids,
        knowledge_date=ctx.time_context.knowledge_date,
        trade_date=ctx.time_context.trade_date,
    )
    market_data = _enrich_with_classification(
        market_data,
        data_feed=data_feed,
        instrument_ids=instrument_ids,
        knowledge_date=ctx.time_context.knowledge_date,
        trade_date=ctx.time_context.trade_date,
    )
    return replace(
        bundle,
        instruments=_exposure_source_instruments(
            bundle.instruments,
            market_data=market_data,
            trade_date=ctx.time_context.trade_date,
        ),
        market_data=market_data,
    )


def build_prediction_aware_bundle_builder(
    *,
    prediction_signals: pl.DataFrame,
    data_feed: DataFeed,
    strategy_id: str,
    run_id: str,
) -> Callable[[StepContext], StrategyInputBundle]:
    """
    Build the exposure-aware bundle plus this session's frozen model scores.

    The frozen prediction frame is keyed ``(trade_date, instrument_id)``;
    each session sees exactly its own scores as the precomputed
    ``signal_value`` column the strategy pipeline already consumes.
    """
    indexed_scores: dict[str, pl.DataFrame] = {}
    if not prediction_signals.is_empty():
        partitioned = prediction_signals.with_columns(
            pl.col("trade_date").cast(pl.String).alias("__ditto_pred_dt")
        ).partition_by("__ditto_pred_dt", as_dict=True, include_key=False)
        indexed_scores = {
            str(key[0]): frame.select(pl.col("instrument_id"), pl.col("signal_value"))
            for key, frame in partitioned.items()
        }

    def _build(ctx: StepContext) -> StrategyInputBundle:
        session_scores = indexed_scores.get(ctx.time_context.trade_date)
        if session_scores is None or session_scores.is_empty():
            # A trading session the frozen frame does not score is an
            # evidence gap, not a signal: fail closed instead of trading
            # null-score instruments ranked by identity.
            raise AppProcessError(
                "frozen prediction frame has no scores for this session",
                details={
                    "code": "REPRODUCIBILITY_FAILED",
                    "reason": "prediction_session_scores_missing",
                    "trade_date": ctx.time_context.trade_date,
                },
            )
        if session_scores.is_duplicated().any():
            raise AppProcessError(
                "frozen prediction frame carries duplicate session scores",
                details={
                    "code": "REPRODUCIBILITY_FAILED",
                    "reason": "prediction_frame_duplicate_session_scores",
                    "trade_date": ctx.time_context.trade_date,
                },
            )
        base = _exposure_aware_bundle(
            ctx,
            data_feed=data_feed,
            strategy_id=strategy_id,
            run_id=run_id,
        )
        return replace(base, signal_values=session_scores)

    return _build


def build_factor_aware_bundle_builder[CompiledT: _CompiledExpressionSet](
    *,
    bridge: _FactorSignalComputer[CompiledT],
    compiled: CompiledT,
    data_feed: DataFeed,
    strategy_id: str,
    run_id: str,
) -> Callable[[StepContext], StrategyInputBundle]:
    """Build a reusable factor-aware input-bundle factory for one run."""
    required = factor_history_days(compiled.expressions)
    lookback_days = (
        max(1, required) if compiled.expressions else REGIME_DEFAULT_LOOKBACK
    )

    def _build(ctx: StepContext) -> StrategyInputBundle:
        return build_factor_bundle(
            ctx=ctx,
            strategy_id=strategy_id,
            run_id=run_id,
            bridge=bridge,
            compiled=compiled,
            data_feed=data_feed,
            lookback_days=lookback_days,
        )

    return _build


def build_factor_bundle[CompiledT: _CompiledExpressionSet](
    *,
    ctx: StepContext,
    strategy_id: str,
    run_id: str,
    bridge: _FactorSignalComputer[CompiledT],
    compiled: CompiledT,
    data_feed: DataFeed,
    lookback_days: int,
) -> StrategyInputBundle:
    """Build one PIT-aware daily bundle and its compiled factor signal values."""
    slice_ = ctx.slice_
    if slice_ is None:
        msg = "slice_ required"
        raise AppProcessError(msg)
    bars = slice_.strategy_bars
    instrument_ids = list(bars)
    if (
        isinstance(data_feed, ProviderBackedDataFeed)
        and slice_.eligible_ids is not None
    ):
        # A realized gap cannot remove a name from its earlier decision universe.
        instrument_ids.extend(
            sorted(
                slice_.eligible_ids.intersection(slice_.unavailable_marks) - bars.keys()
            )
        )
    if not instrument_ids:
        bundle = build_input_bundle(
            ctx.time_context.trade_date,
            strategy_id,
            run_id,
            bars,
            slice_.benchmark_close,
        )
        if (
            isinstance(data_feed, ProviderBackedDataFeed)
            and data_feed.participation is not None
        ):
            data_feed.record_factor_coverage(
                ctx.time_context.trade_date,
                pl.DataFrame(schema={"signal_value": pl.Float64}),
                {},
                {},
            )
            return replace(bundle, decision_data_unavailable=True)
        return bundle

    instruments = pl.DataFrame({"instrument_id": instrument_ids})
    history_df = data_feed.get_history(
        instrument_ids,
        ctx.time_context.knowledge_date.isoformat(),
        lookback_days,
    )
    if history_df.is_empty():
        if (
            not isinstance(data_feed, ProviderBackedDataFeed)
            or not data_feed.rank_available
        ):
            raise AppProcessError("factor history is empty at the knowledge cutoff")
        signals = instruments.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("signal_value")
        )
        data_feed.record_factor_coverage(
            ctx.time_context.trade_date,
            signals,
            {},
            dict.fromkeys(instrument_ids, "回看窗口缺报价"),
        )
        empty = build_input_bundle(
            ctx.time_context.trade_date, strategy_id, run_id, {}, slice_.benchmark_close
        )
        return replace(
            empty,
            instruments=instruments,
            signal_values=signals,
            decision_data_unavailable=True,
        )
    # Rolling and shift operators now both evaluate symmetrically on the true
    # visible historical bars (controlled by QueryClock / knowledge_date),
    # without duplicating the final bar during signal computation.
    # For scoring, tag each instrument's last visible bar with quote_trade_date
    # and join fundamentals/classification onto it; for bundle.market_data,
    # retain all historical trade_date rows plus the decision-date snapshot row.
    scoring_base = history_df.select(
        "instrument_id",
        "open",
        "high",
        "low",
        "close",
        "volume",
        pl.col("raw_close").cast(pl.Float64)
        if "raw_close" in history_df.columns
        else pl.lit(None, dtype=pl.Float64).alias("raw_close"),
        pl.col("trade_date").cast(pl.String),
    ).sort("trade_date")
    last_bar_mask = pl.int_range(0, pl.len()).over("instrument_id") == (
        pl.len().over("instrument_id") - 1
    )
    scoring_market = scoring_base.with_columns(
        pl.when(last_bar_mask)
        .then(pl.col("trade_date").cast(pl.Date))
        .otherwise(pl.lit(None, dtype=pl.Date))
        .alias("quote_trade_date"),
        pl.when(last_bar_mask)
        .then(pl.lit(ctx.time_context.trade_date))
        .otherwise(pl.col("trade_date"))
        .alias("trade_date"),
    ).sort("trade_date")

    scoring_market = _enrich_with_fundamentals(
        scoring_market,
        data_feed=data_feed,
        instrument_ids=instrument_ids,
        knowledge_date=ctx.time_context.knowledge_date,
        trade_date=ctx.time_context.trade_date,
    )
    scoring_market = _enrich_with_classification(
        scoring_market,
        data_feed=data_feed,
        instrument_ids=instrument_ids,
        knowledge_date=ctx.time_context.knowledge_date,
        trade_date=ctx.time_context.trade_date,
    )
    instruments = _exposure_source_instruments(
        instruments,
        market_data=scoring_market,
        trade_date=ctx.time_context.trade_date,
    )

    required_fundamentals = {
        dependency.removeprefix("fundamentals.")
        for expression in compiled.expressions
        for dependency in expression.analysis.dependencies
        if dependency.startswith("fundamentals.")
        or dependency in {"earnings_per_share", "eps_valuation_close"}
    }
    scoring_market = scoring_market.with_columns(
        pl.lit(None, dtype=pl.Float64).alias(column)
        for column in sorted(required_fundamentals.difference(scoring_market.columns))
    )

    incomplete = (
        data_feed.incomplete_history(
            history_df, ctx.time_context.knowledge_date.isoformat(), instrument_ids
        )
        if isinstance(data_feed, ProviderBackedDataFeed)
        else {}
    )
    scoring_data = (
        scoring_market.filter(~pl.col("instrument_id").is_in(list(incomplete)))
        if incomplete
        else scoring_market
    )
    signals = bridge.compute_signals(scoring_data, compiled)
    decision_rows = scoring_market.filter(
        pl.col("trade_date") == ctx.time_context.trade_date
    )
    market_data = pl.concat([scoring_base, decision_rows], how="diagonal").sort(
        "trade_date"
    )
    if incomplete:
        signals = instruments.select("instrument_id").join(
            signals, on="instrument_id", how="left", validate="1:1"
        )
    if (
        isinstance(data_feed, ProviderBackedDataFeed)
        and data_feed.participation is not None
    ):
        names = {
            factor_value_column(i): compiled.input_labels[i]
            if compiled.input_labels
            else expr.derived_id
            for i, (expr, weight) in enumerate(
                zip(compiled.expressions, compiled.weights, strict=True)
            )
            if weight
        }
        data_feed.record_factor_coverage(
            ctx.time_context.trade_date, signals, names, incomplete
        )
    return StrategyInputBundle(
        trade_date=ctx.time_context.trade_date,
        strategy_id=strategy_id,
        run_id=run_id,
        instruments=instruments,
        market_data=market_data,
        signal_values=signals,
        decision_data_unavailable=signals["signal_value"].null_count()
        == signals.height,
        benchmark_close=getattr(slice_, "benchmark_close", None),
    )


def _exposure_source_instruments(
    instruments: pl.DataFrame,
    *,
    market_data: pl.DataFrame,
    trade_date: str,
) -> pl.DataFrame:
    """Carry current PIT exposure columns through every strategy stage."""
    exposure_columns = tuple(
        column
        for column in ("sector_id", "market_cap")
        if column in market_data.columns
    )
    if not exposure_columns or "trade_date" not in market_data.columns:
        return instruments
    current = market_data.filter(pl.col("trade_date") == trade_date).select(
        "instrument_id",
        *exposure_columns,
    )
    if current.is_empty():
        return instruments
    return instruments.join(current, on="instrument_id", how="left")


def _enrich_with_fundamentals(
    market_data: pl.DataFrame,
    *,
    data_feed: DataFeed,
    instrument_ids: list[InstrumentId],
    knowledge_date: date,
    trade_date: str,
) -> pl.DataFrame:
    """Join the PIT fundamental snapshot to current-day rows."""
    if market_data.is_empty() or not instrument_ids:
        return market_data

    fundamental_df = data_feed.get_fundamental_snapshot(instrument_ids, knowledge_date)
    if fundamental_df.is_empty():
        return market_data

    today_mask = market_data["trade_date"] == trade_date
    today_rows = market_data.filter(today_mask)
    if today_rows.is_empty():
        return market_data

    history_rows = market_data.filter(~today_mask)
    today_rows = today_rows.join(fundamental_df, on="instrument_id", how="left")
    if "eps" in today_rows.columns and "earnings_per_share" not in today_rows.columns:
        today_rows = today_rows.with_columns(pl.col("eps").alias("earnings_per_share"))
    if {"eps", "raw_close"}.issubset(today_rows.columns):
        price = pl.col("raw_close")
        eligible = price.is_finite() & (price > 0)
        quote_date = pl.col("quote_trade_date")
        if "eps_basis_floor" in today_rows.columns:
            eligible &= pl.col("eps_basis_floor") <= quote_date
        if "eps_basis_from" in today_rows.columns:
            first, last = pl.col("eps_basis_from"), pl.col("eps_basis_until")
            eligible &= (first.is_null() | (first <= quote_date)) & (
                last.is_null() | (quote_date < last)
            )
        today_rows = today_rows.with_columns(
            pl.when(eligible).then(price).alias("eps_valuation_close"),
        ).with_columns(
            pl.when(pl.col("eps") != 0)
            .then(pl.col("eps_valuation_close") / pl.col("eps"))
            .cast(pl.Float64)
            .alias("pe_ratio"),
        )

    enriched = pl.concat([today_rows, history_rows], how="diagonal_relaxed")
    if "trade_date" in enriched.columns:
        enriched = enriched.sort("trade_date")
    return enriched


def _enrich_with_classification(
    market_data: pl.DataFrame,
    *,
    data_feed: DataFeed,
    instrument_ids: list[InstrumentId],
    knowledge_date: date,
    trade_date: str,
) -> pl.DataFrame:
    """Join the PIT classification snapshot to current-day rows."""
    if market_data.is_empty() or not instrument_ids:
        return market_data

    classification_df = data_feed.get_classification_snapshot(
        instrument_ids,
        knowledge_date,
    )
    if classification_df.is_empty():
        return market_data

    today_mask = market_data["trade_date"] == trade_date
    today_rows = market_data.filter(today_mask)
    if today_rows.is_empty():
        return market_data

    history_rows = market_data.filter(~today_mask)
    today_rows = today_rows.join(classification_df, on="instrument_id", how="left")

    enriched = pl.concat([today_rows, history_rows], how="diagonal_relaxed")
    if "trade_date" in enriched.columns:
        enriched = enriched.sort("trade_date")
    return enriched
