"""Screener v2 reusing StrategySpec Block 1+2 with lossless draft conversion."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from hashlib import sha256
from typing import Literal

import polars as pl
from ditto_platform.foundation import json_dumps_bytes

from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    FilterOperator,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategySpec,
    StrategySpecValidationError,
    UniverseMaskBlock,
)

__all__ = [
    "FilterOperator",
    "ScreenerBlockRunner",
    "ScreenerCandidate",
    "ScreenerChangeItem",
    "ScreenerChangeList",
    "ScreenerChangeSource",
    "ScreenerChangeStatus",
    "ScreenerFilterRule",
    "ScreenerRunSnapshot",
    "ScreenerSpec",
    "ScreenerTemporalContext",
    "apply_filter_rules",
    "apply_market_cap_bounds",
]

type ScreenerChangeKind = Literal["added", "exited"]
type ScreenerChangeStatus = Literal[
    "no_watched_rules",
    "waiting_close",
    "no_comparable_prior",
    "no_changes",
    "changes_found",
]


@dataclass(frozen=True, slots=True)
class ScreenerSpec:
    """Screener v2 definition strictly reusing Block 1 (Universe) + Block 2 (Alpha)."""

    screener_id: str
    name: str
    universe: UniverseMaskBlock
    alpha: AlphaRankingBlock
    filter_rules: tuple[ScreenerFilterRule, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        """Validate screener identity and name."""
        if not self.screener_id.strip():
            raise StrategySpecValidationError("screener_id must be non-empty")
        if not self.name.strip():
            raise StrategySpecValidationError("screener name must be non-empty")

    @property
    def spec_hash(self) -> str:
        """Canonical SHA-256 hash over Block 1 + Block 2 + filter rules."""
        payload = {
            "schema_version": 2,
            "universe": self.universe.to_canonical_dict(),
            "alpha": self.alpha.to_canonical_dict(),
            "filter_rules": [r.to_canonical_dict() for r in self.filter_rules],
        }
        encoded = json_dumps_bytes(payload, sort_keys=True)
        return f"screener-v2:sha256:{sha256(encoded).hexdigest()}"


@dataclass(frozen=True, slots=True)
class ScreenerTemporalContext:
    """Explicit dual-temporal triad separating observation, close basis, & execution."""

    observation_date: date
    basis_close_date: date
    earliest_executable_date: date


@dataclass(frozen=True, slots=True)
class ScreenerCandidate:
    """One ranked instrument emitted by a ScreenerBlockRunner execution."""

    instrument_id: int
    ticker: str
    name: str
    rank: int
    score: float
    hit_value: float | None = None
    threshold: float | None = None
    metric_label: str = ""
    is_tradable: bool = True
    close: float | None = None
    sparkline_10d: tuple[float, ...] = ()
    prev_rank: int | None = None
    stay_days: int = 1
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None


@dataclass(frozen=True, slots=True)
class ScreenerRunSnapshot:
    """Persisted post-close screener snapshot for one spec_hash and trade_date."""

    run_id: str
    screener_id: str
    screener_name: str
    spec_hash: str
    trade_date: date
    as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"]
    candidates: tuple[ScreenerCandidate, ...]
    created_at: datetime
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None
    temporal_context: ScreenerTemporalContext | None = None


@dataclass(frozen=True, slots=True)
class ScreenerChangeSource:
    """One screener's add/exit evidence for an aggregated instrument row."""

    screener_id: str
    screener_name: str
    change_kind: ScreenerChangeKind
    current_date: date
    comparison_date: date
    rank: int | None
    score: float | None
    hit_value: float | None
    threshold: float | None
    metric_label: str = ""
    prev_rank: int | None = None
    stay_days: int | None = None
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None


@dataclass(frozen=True, slots=True)
class ScreenerChangeItem:
    """Per-instrument aggregated change row across 1+ watched screeners."""

    instrument_id: int
    ticker: str
    name: str
    close: float | None
    sparkline_10d: tuple[float, ...]
    sources: tuple[ScreenerChangeSource, ...]


@dataclass(frozen=True, slots=True)
class ScreenerChangeList:
    """Honest status + aggregated instrument rows for daily post-close changes."""

    observation_date: date
    status: ScreenerChangeStatus
    items: tuple[ScreenerChangeItem, ...]
    comparable_screener_count: int
    watched_screener_count: int
    temporal_context: ScreenerTemporalContext | None = None


def _resolve_filter_column(
    raw_column: str,
    available_columns: Collection[str],
    column_resolver: Callable[[str], str] | None = None,
) -> str:
    col_name = raw_column.strip()
    if col_name in available_columns:
        return col_name
    if column_resolver is not None:
        resolved = column_resolver(col_name)
        if resolved in available_columns:
            return resolved
    return col_name


def _apply_rule_expr(rule: ScreenerFilterRule, *, column: str | None = None) -> pl.Expr:
    col = pl.col(column or rule.column).cast(pl.Float64, strict=False)
    if rule.operator == "gt":
        return col.is_not_null() & (col > rule.threshold)
    if rule.operator == "gte":
        return col.is_not_null() & (col >= rule.threshold)
    if rule.operator == "lt":
        return col.is_not_null() & (col < rule.threshold)
    return col.is_not_null() & (col <= rule.threshold)


def apply_market_cap_bounds(
    frame: pl.DataFrame,
    *,
    min_market_cap: float | None,
    max_market_cap: float | None,
) -> pl.DataFrame:
    """Apply Block 1 market-cap bounds, failing closed when column is absent."""
    if min_market_cap is None and max_market_cap is None:
        return frame
    if frame.is_empty():
        return frame
    mv_col: str | None = None
    for candidate in (
        "eq.total_market_cap",
        "total_market_cap",
        "eq.total_mv",
        "total_mv",
    ):
        if candidate in frame.columns:
            mv_col = candidate
            break
    if mv_col is None:
        raise StrategySpecValidationError(
            "market-cap filter requires 'eq.total_market_cap' or "
            "'total_market_cap' column in panel"
        )
    col = pl.col(mv_col).cast(pl.Float64, strict=False)
    out = frame.filter(col.is_not_null() & col.is_finite())
    if min_market_cap is not None:
        out = out.filter(col >= min_market_cap)
    if max_market_cap is not None:
        out = out.filter(col <= max_market_cap)
    return out


def apply_filter_rules(
    frame: pl.DataFrame,
    rules: Sequence[ScreenerFilterRule],
    *,
    column_resolver: Callable[[str], str] | None = None,
) -> pl.DataFrame:
    """Apply explicit threshold filter rules, failing closed on missing columns."""
    if not rules or frame.is_empty():
        return frame
    out = frame
    for rule in rules:
        col_name = _resolve_filter_column(
            rule.column, out.columns, column_resolver=column_resolver
        )
        if col_name not in out.columns:
            raise StrategySpecValidationError(
                f"unknown screener filter column: {col_name!r}"
            )
        out = out.filter(_apply_rule_expr(rule, column=col_name))
    return out


def _filter_screener_panel(
    scored_panel: pl.DataFrame,
    *,
    spec: ScreenerSpec,
    trade_date: date,
    as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"],
    runner: ScreenerBlockRunner,
) -> pl.DataFrame:
    day_df = scored_panel
    if "trade_date" in day_df.columns:
        if as_of_phase == "PRE_OPEN":
            prior_df = day_df.filter(pl.col("trade_date") < trade_date)
            if prior_df.is_empty():
                day_df = prior_df
            else:
                latest_visible = prior_df.select(pl.col("trade_date").max()).item()
                day_df = prior_df.filter(pl.col("trade_date") == latest_visible)
        else:
            day_df = day_df.filter(pl.col("trade_date") == trade_date)
    if runner._tradable_col in day_df.columns:
        day_df = day_df.filter(pl.col(runner._tradable_col).fill_null(False))
    day_df = apply_market_cap_bounds(
        day_df,
        min_market_cap=spec.universe.min_market_cap,
        max_market_cap=spec.universe.max_market_cap,
    )
    all_rules = tuple(dict.fromkeys((*spec.alpha.filter_rules, *spec.filter_rules)))
    if runner._score_col not in day_df.columns:
        day_df = day_df.with_columns(pl.lit(0.0).alias(runner._score_col))
    day_df = apply_filter_rules(
        day_df, all_rules, column_resolver=runner._column_resolver
    )
    return (
        day_df.filter(
            pl.col(runner._score_col).is_not_null()
            & pl.col(runner._score_col).is_finite()
        )
        .sort([runner._score_col, "instrument_id"], descending=[True, False])
        .head(spec.alpha.top_k)
    )


def _accumulate_pair_changes(
    current: ScreenerRunSnapshot,
    prior: ScreenerRunSnapshot,
    *,
    sources_by_iid: dict[int, list[ScreenerChangeSource]],
    meta_by_iid: dict[int, tuple[date, ScreenerCandidate]],
) -> None:
    cur_map = {c.instrument_id: c for c in current.candidates}
    prev_map = {c.instrument_id: c for c in prior.candidates}
    for iid in sorted(cur_map.keys() | prev_map.keys()):
        hit = cur_map.get(iid)
        prev = prev_map.get(iid)
        cand = hit if hit is not None else prev_map[iid]
        entry_thr = (
            current.entry_rank_threshold
            if hit is None
            else hit.entry_rank_threshold or current.entry_rank_threshold
        )
        exit_thr = (
            current.exit_rank_threshold
            if hit is None
            else hit.exit_rank_threshold or current.exit_rank_threshold
        )
        kind: ScreenerChangeKind
        if prev is None:
            kind = "added"
        elif hit is None:
            kind = "exited"
        elif entry_thr and prev.rank > entry_thr >= hit.rank:
            kind = "added"
        elif exit_thr and prev.rank <= exit_thr < hit.rank:
            kind = "exited"
        else:
            continue
        # An exit with no current price carries the comparison close. Prefer any
        # observation-day source, otherwise the most recent comparison.
        price_day = current.trade_date if hit is not None else prior.trade_date
        if iid not in meta_by_iid or meta_by_iid[iid][0] < price_day:
            meta_by_iid[iid] = (price_day, cand)
        sources_by_iid.setdefault(iid, []).append(
            ScreenerChangeSource(
                screener_id=current.screener_id,
                screener_name=current.screener_name,
                change_kind=kind,
                current_date=current.trade_date,
                comparison_date=prior.trade_date,
                rank=hit.rank if hit is not None else None,
                score=cand.score,
                hit_value=cand.hit_value,
                threshold=cand.threshold,
                metric_label=cand.metric_label,
                prev_rank=prev.rank if prev is not None else None,
                stay_days=cand.stay_days,
                entry_rank_threshold=entry_thr,
                exit_rank_threshold=exit_thr,
            )
        )


def _compute_prior_rank_and_stay_days(
    prior_snapshots: Sequence[ScreenerRunSnapshot],
) -> tuple[dict[int, int], dict[int, int]]:
    """Derive ``prev_rank`` and consecutive ``stay_days`` from newest-first runs."""
    ordered = sorted(prior_snapshots, key=lambda s: s.trade_date, reverse=True)
    if not ordered:
        return {}, {}
    prev_rank_map = {c.instrument_id: c.rank for c in ordered[0].candidates}
    prior_streak: dict[int, int] = {}
    for iid in prev_rank_map:
        streak = 0
        for snap in ordered:
            if any(c.instrument_id == iid for c in snap.candidates):
                streak += 1
            else:
                break
        prior_streak[iid] = streak
    return prev_rank_map, prior_streak


class ScreenerBlockRunner:
    """Pure Block 1+2 screener evaluator, daily change aggregator, and converter."""

    def __init__(
        self,
        *,
        score_col: str = "score",
        tradable_col: str = "__tradable_mask__",
        column_resolver: Callable[[str], str] | None = None,
    ) -> None:
        self._score_col = score_col
        self._tradable_col = tradable_col
        self._column_resolver = column_resolver

    def run_on_panel(
        self,
        *,
        spec: ScreenerSpec,
        scored_panel: pl.DataFrame,
        trade_date: date,
        as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"],
        created_at: datetime,
        sparklines: Mapping[int, tuple[float, ...]] | None = None,
    ) -> ScreenerRunSnapshot:
        """
        Rank eligible rows on ``trade_date`` using Block 1 mask + Block 2 score.

        ``scored_panel`` must already be PIT-truncated to ``<= trade_date``.
        """
        resolved_entry = spec.alpha.top_k
        resolved_exit = max(resolved_entry, round(resolved_entry * 1.5))
        if scored_panel.is_empty():
            run_id = _build_run_id(
                spec.screener_id, spec.spec_hash, trade_date, as_of_phase
            )
            return ScreenerRunSnapshot(
                run_id=run_id,
                screener_id=spec.screener_id,
                screener_name=spec.name,
                spec_hash=spec.spec_hash,
                trade_date=trade_date,
                as_of_phase=as_of_phase,
                candidates=(),
                created_at=created_at,
                entry_rank_threshold=resolved_entry,
                exit_rank_threshold=resolved_exit,
            )

        day_df = _filter_screener_panel(
            scored_panel,
            spec=spec,
            trade_date=trade_date,
            as_of_phase=as_of_phase,
            runner=self,
        )
        primary_rule = spec.filter_rules[0] if spec.filter_rules else None
        primary_col = (
            _resolve_filter_column(
                primary_rule.column,
                day_df.columns,
                column_resolver=self._column_resolver,
            )
            if primary_rule is not None
            else None
        )
        spark_map = sparklines or {}
        candidates: list[ScreenerCandidate] = []
        for idx, row in enumerate(day_df.iter_rows(named=True), start=1):
            iid = int(row["instrument_id"])
            score_val = float(row[self._score_col])
            hit_val: float | None = score_val
            threshold_val: float | None = None
            metric_label = (
                spec.alpha.factors[0].name if spec.alpha.factors else "alpha_score"
            )
            if (
                primary_rule is not None
                and primary_col is not None
                and primary_col in row
            ):
                raw_hit = row[primary_col]
                hit_val = float(raw_hit) if raw_hit is not None else None
                threshold_val = primary_rule.threshold
                metric_label = primary_rule.label or primary_rule.column
            raw_close = row.get("close")
            candidates.append(
                ScreenerCandidate(
                    instrument_id=iid,
                    ticker=str(row.get("ticker") or row.get("ts_code") or f"{iid:06d}"),
                    name=str(row.get("name") or f"Instrument-{iid}"),
                    rank=idx,
                    score=score_val,
                    hit_value=hit_val,
                    threshold=threshold_val,
                    metric_label=metric_label,
                    is_tradable=bool(row.get(self._tradable_col, True)),
                    close=float(raw_close) if raw_close is not None else None,
                    sparkline_10d=spark_map.get(iid, ()),
                    prev_rank=None,
                    stay_days=1,
                    entry_rank_threshold=resolved_entry,
                    exit_rank_threshold=resolved_exit,
                )
            )
        return ScreenerRunSnapshot(
            run_id=_build_run_id(
                spec.screener_id, spec.spec_hash, trade_date, as_of_phase
            ),
            screener_id=spec.screener_id,
            screener_name=spec.name,
            spec_hash=spec.spec_hash,
            trade_date=trade_date,
            as_of_phase=as_of_phase,
            candidates=tuple(candidates),
            created_at=created_at,
            entry_rank_threshold=resolved_entry,
            exit_rank_threshold=resolved_exit,
        )

    def enrich_snapshot(
        self,
        snapshot: ScreenerRunSnapshot,
        *,
        prior_snapshots: Sequence[ScreenerRunSnapshot] = (),
        entry_rank_threshold: int | None = None,
        exit_rank_threshold: int | None = None,
        temporal_context: ScreenerTemporalContext | None = None,
    ) -> ScreenerRunSnapshot:
        """Attach ``prev_rank``, ``stay_days``, rank thresholds & dual-temporal ctx."""
        resolved_entry = (
            entry_rank_threshold
            if entry_rank_threshold is not None
            else snapshot.entry_rank_threshold
        )
        resolved_exit = (
            exit_rank_threshold
            if exit_rank_threshold is not None
            else snapshot.exit_rank_threshold
        )
        prev_rank_map, prior_streak = _compute_prior_rank_and_stay_days(prior_snapshots)
        enriched_candidates = tuple(
            ScreenerCandidate(
                instrument_id=c.instrument_id,
                ticker=c.ticker,
                name=c.name,
                rank=c.rank,
                score=c.score,
                hit_value=c.hit_value,
                threshold=c.threshold,
                metric_label=c.metric_label,
                is_tradable=c.is_tradable,
                close=c.close,
                sparkline_10d=c.sparkline_10d,
                prev_rank=prev_rank_map.get(c.instrument_id),
                stay_days=1 + prior_streak.get(c.instrument_id, 0),
                entry_rank_threshold=resolved_entry,
                exit_rank_threshold=resolved_exit,
            )
            for c in snapshot.candidates
        )
        return ScreenerRunSnapshot(
            run_id=snapshot.run_id,
            screener_id=snapshot.screener_id,
            screener_name=snapshot.screener_name,
            spec_hash=snapshot.spec_hash,
            trade_date=snapshot.trade_date,
            as_of_phase=snapshot.as_of_phase,
            candidates=enriched_candidates,
            created_at=snapshot.created_at,
            entry_rank_threshold=resolved_entry,
            exit_rank_threshold=resolved_exit,
            temporal_context=(
                temporal_context
                if temporal_context is not None
                else snapshot.temporal_context
            ),
        )

    def compute_change_list(
        self,
        *,
        observation_date: date,
        watched_pairs: Sequence[
            tuple[ScreenerRunSnapshot | None, ScreenerRunSnapshot | None]
        ],
        temporal_context: ScreenerTemporalContext | None = None,
    ) -> ScreenerChangeList:
        """
        Compute aggregated membership changes and rank crossings across screeners.

        Each tuple is ``(current_run, prior_same_spec_run)``.
        Honest status states:
        - ``no_watched_rules``: zero watched screeners configured
        - ``waiting_close``: watched rules exist without a run on ``observation_date``
        - ``no_comparable_prior``: current runs exist without a prior match
        - ``no_changes``: comparable pairs exist and added/exited set is empty
        - ``changes_found``: at least one added or exited instrument
        """
        watched_count = len(watched_pairs)
        if watched_count == 0:
            return ScreenerChangeList(
                observation_date=observation_date,
                status="no_watched_rules",
                items=(),
                comparable_screener_count=0,
                watched_screener_count=0,
                temporal_context=temporal_context,
            )
        if not any(cur is not None for cur, _ in watched_pairs):
            return ScreenerChangeList(
                observation_date=observation_date,
                status="waiting_close",
                items=(),
                comparable_screener_count=0,
                watched_screener_count=watched_count,
                temporal_context=temporal_context,
            )

        comparable_count = 0
        sources_by_iid: dict[int, list[ScreenerChangeSource]] = {}
        meta_by_iid: dict[int, tuple[date, ScreenerCandidate]] = {}

        for current, prior in watched_pairs:
            if (
                current is None
                or prior is None
                or current.spec_hash != prior.spec_hash
                or prior.trade_date >= current.trade_date
            ):
                continue
            comparable_count += 1
            _accumulate_pair_changes(
                current,
                prior,
                sources_by_iid=sources_by_iid,
                meta_by_iid=meta_by_iid,
            )

        if comparable_count == 0:
            return ScreenerChangeList(
                observation_date=observation_date,
                status="no_comparable_prior",
                items=(),
                comparable_screener_count=0,
                watched_screener_count=watched_count,
                temporal_context=temporal_context,
            )
        if not sources_by_iid:
            return ScreenerChangeList(
                observation_date=observation_date,
                status="no_changes",
                items=(),
                comparable_screener_count=comparable_count,
                watched_screener_count=watched_count,
                temporal_context=temporal_context,
            )

        items = tuple(
            ScreenerChangeItem(
                instrument_id=iid,
                ticker=meta_by_iid[iid][1].ticker,
                name=meta_by_iid[iid][1].name,
                close=meta_by_iid[iid][1].close,
                sparkline_10d=meta_by_iid[iid][1].sparkline_10d,
                sources=tuple(sources_by_iid[iid]),
            )
            for iid in sorted(sources_by_iid)
        )
        return ScreenerChangeList(
            observation_date=observation_date,
            status="changes_found",
            items=items,
            comparable_screener_count=comparable_count,
            watched_screener_count=watched_count,
            temporal_context=temporal_context,
        )

    def to_strategy_draft(
        self,
        spec: ScreenerSpec,
        *,
        strategy_id: str,
        now: datetime,
        name: str | None = None,
        description: str | None = None,
    ) -> StrategySpec:
        """Convert Screener v2 (Block 1+2) to a 5-block Draft with 0% loss."""
        merged_rules = tuple(
            dict.fromkeys((*spec.alpha.filter_rules, *spec.filter_rules))
        )
        lossless_alpha = replace(spec.alpha, filter_rules=merged_rules)
        resolved_allocation = AllocationRebalanceBlock(
            enter_rank=spec.alpha.top_k,
            exit_rank=max(spec.alpha.top_k, round(spec.alpha.top_k * 1.5)),
        )
        return StrategySpec(
            strategy_id=strategy_id,
            version=1,
            name=name or spec.name,
            description=(
                description
                if description is not None
                else (spec.description or f"Converted from screener {spec.screener_id}")
            ),
            universe=spec.universe,
            alpha=lossless_alpha,
            regime=RegimeExitBlock(),
            allocation=resolved_allocation,
            execution=ExecutionAssumptionsBlock(),
            state="draft",
            source_screener_id=spec.screener_id,
            created_at=now,
            updated_at=now,
        )


def _build_run_id(
    screener_id: str,
    spec_hash: str,
    trade_date: date,
    as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"],
) -> str:
    digest = sha256(
        f"{screener_id}\x00{spec_hash}\x00{trade_date.isoformat()}\x00{as_of_phase}".encode()
    ).hexdigest()[:16]
    return f"scr-run:{trade_date.isoformat()}:{digest}"
