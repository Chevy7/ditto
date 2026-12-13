"""Screener v2 reusing StrategySpecV3 Block 1+2 with lossless draft conversion."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from math import isfinite
from typing import Literal

import orjson
import polars as pl

from ditto_strategy.spec_v3.models import (
    AllocationRebalanceBlock,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpecV3,
    StrategySpecV3Error,
    UniverseMaskBlock,
)

__all__ = [
    "ScreenerBlockRunner",
    "ScreenerCandidate",
    "ScreenerChangeItem",
    "ScreenerChangeList",
    "ScreenerChangeSource",
    "ScreenerChangeStatus",
    "ScreenerFilterRule",
    "ScreenerRunSnapshot",
    "ScreenerSpec",
]

type FilterOperator = Literal["gt", "gte", "lt", "lte"]
type ScreenerChangeKind = Literal["added", "exited"]
type ScreenerChangeStatus = Literal[
    "waiting_close",
    "no_comparable_prior",
    "no_changes",
    "changes_found",
]


@dataclass(frozen=True, slots=True)
class ScreenerFilterRule:
    """Optional threshold predicate over a scored/feature column."""

    column: str
    operator: FilterOperator
    threshold: float
    label: str = ""

    def __post_init__(self) -> None:
        """Validate filter column, operator, and finite threshold."""
        if not self.column.strip():
            raise StrategySpecV3Error("filter rule column must be non-empty")
        if self.operator not in ("gt", "gte", "lt", "lte"):
            raise StrategySpecV3Error(f"unsupported filter operator: {self.operator!r}")
        if not isfinite(self.threshold):
            raise StrategySpecV3Error("filter rule threshold must be finite")

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically."""
        return {
            "column": self.column.strip(),
            "operator": self.operator,
            "threshold": float(self.threshold),
            "label": self.label.strip(),
        }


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
            raise StrategySpecV3Error("screener_id must be non-empty")
        if not self.name.strip():
            raise StrategySpecV3Error("screener name must be non-empty")

    @property
    def spec_hash(self) -> str:
        """Canonical SHA-256 hash over Block 1 + Block 2 + filter rules."""
        payload = {
            "schema_version": 2,
            "universe": self.universe.to_canonical_dict(),
            "alpha": self.alpha.to_canonical_dict(),
            "filter_rules": [r.to_canonical_dict() for r in self.filter_rules],
        }
        encoded = orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)
        return f"screener-v2:sha256:{sha256(encoded).hexdigest()}"


@dataclass(frozen=True, slots=True)
class ScreenerCandidate:
    """One ranked instrument emitted by a ScreenerBlockRunner execution."""

    instrument_id: int
    ts_code: str
    name: str
    rank: int
    score: float
    hit_value: float | None = None
    threshold: float | None = None
    metric_label: str = ""
    is_tradable: bool = True
    close: float | None = None
    sparkline_10d: tuple[float, ...] = ()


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


@dataclass(frozen=True, slots=True)
class ScreenerChangeItem:
    """Per-instrument aggregated change row across 1+ watched screeners."""

    instrument_id: int
    ts_code: str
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


def _apply_rule_expr(rule: ScreenerFilterRule) -> pl.Expr:
    col = pl.col(rule.column).cast(pl.Float64, strict=False)
    if rule.operator == "gt":
        return col.is_not_null() & (col > rule.threshold)
    if rule.operator == "gte":
        return col.is_not_null() & (col >= rule.threshold)
    if rule.operator == "lt":
        return col.is_not_null() & (col < rule.threshold)
    return col.is_not_null() & (col <= rule.threshold)


def _filter_screener_panel(
    scored_panel: pl.DataFrame,
    *,
    spec: ScreenerSpec,
    trade_date: date,
    score_col: str,
    tradable_col: str,
) -> pl.DataFrame:
    day_df = scored_panel
    if "trade_date" in day_df.columns:
        day_df = day_df.filter(pl.col("trade_date") == trade_date)
    if tradable_col in day_df.columns:
        day_df = day_df.filter(pl.col(tradable_col).fill_null(False))
    if spec.universe.min_market_cap is not None and "total_mv" in day_df.columns:
        day_df = day_df.filter(pl.col("total_mv") >= spec.universe.min_market_cap)
    if spec.universe.max_market_cap is not None and "total_mv" in day_df.columns:
        day_df = day_df.filter(pl.col("total_mv") <= spec.universe.max_market_cap)
    for rule in spec.filter_rules:
        if rule.column in day_df.columns:
            day_df = day_df.filter(_apply_rule_expr(rule))
    if score_col not in day_df.columns:
        day_df = day_df.with_columns(pl.lit(0.0).alias(score_col))
    return (
        day_df.filter(pl.col(score_col).is_not_null() & pl.col(score_col).is_finite())
        .sort([score_col, "instrument_id"], descending=[True, False])
        .head(spec.alpha.top_k)
    )


def _accumulate_pair_changes(
    current: ScreenerRunSnapshot,
    prior: ScreenerRunSnapshot,
    *,
    sources_by_iid: dict[int, list[ScreenerChangeSource]],
    meta_by_iid: dict[int, ScreenerCandidate],
) -> None:
    cur_map = {c.instrument_id: c for c in current.candidates}
    prev_map = {c.instrument_id: c for c in prior.candidates}
    for change_kind, iids, src_map in (
        ("added", sorted(set(cur_map) - set(prev_map)), cur_map),
        ("exited", sorted(set(prev_map) - set(cur_map)), prev_map),
    ):
        kind: ScreenerChangeKind = "added" if change_kind == "added" else "exited"
        for iid in iids:
            cand = src_map[iid]
            meta_by_iid.setdefault(iid, cand)
            sources_by_iid.setdefault(iid, []).append(
                ScreenerChangeSource(
                    screener_id=current.screener_id,
                    screener_name=current.screener_name,
                    change_kind=kind,
                    current_date=current.trade_date,
                    comparison_date=prior.trade_date,
                    rank=cand.rank,
                    score=cand.score,
                    hit_value=cand.hit_value,
                    threshold=cand.threshold,
                    metric_label=cand.metric_label,
                )
            )


class ScreenerBlockRunner:
    """Pure Block 1+2 screener evaluator, daily change aggregator, and converter."""

    def __init__(
        self,
        *,
        score_col: str = "score",
        tradable_col: str = "__tradable_mask__",
    ) -> None:
        self._score_col = score_col
        self._tradable_col = tradable_col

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
        if scored_panel.is_empty():
            run_id = _build_run_id(spec.screener_id, spec.spec_hash, trade_date)
            return ScreenerRunSnapshot(
                run_id=run_id,
                screener_id=spec.screener_id,
                screener_name=spec.name,
                spec_hash=spec.spec_hash,
                trade_date=trade_date,
                as_of_phase=as_of_phase,
                candidates=(),
                created_at=created_at,
            )

        day_df = _filter_screener_panel(
            scored_panel,
            spec=spec,
            trade_date=trade_date,
            score_col=self._score_col,
            tradable_col=self._tradable_col,
        )
        primary_rule = spec.filter_rules[0] if spec.filter_rules else None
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
            if primary_rule is not None and primary_rule.column in row:
                raw_hit = row[primary_rule.column]
                hit_val = float(raw_hit) if raw_hit is not None else None
                threshold_val = primary_rule.threshold
                metric_label = primary_rule.label or primary_rule.column
            raw_close = row.get("close")
            candidates.append(
                ScreenerCandidate(
                    instrument_id=iid,
                    ts_code=str(row.get("ts_code") or f"{iid:06d}"),
                    name=str(row.get("name") or f"Instrument-{iid}"),
                    rank=idx,
                    score=score_val,
                    hit_value=hit_val,
                    threshold=threshold_val,
                    metric_label=metric_label,
                    is_tradable=bool(row.get(self._tradable_col, True)),
                    close=float(raw_close) if raw_close is not None else None,
                    sparkline_10d=spark_map.get(iid, ()),
                )
            )
        return ScreenerRunSnapshot(
            run_id=_build_run_id(spec.screener_id, spec.spec_hash, trade_date),
            screener_id=spec.screener_id,
            screener_name=spec.name,
            spec_hash=spec.spec_hash,
            trade_date=trade_date,
            as_of_phase=as_of_phase,
            candidates=tuple(candidates),
            created_at=created_at,
        )

    def compute_change_list(
        self,
        *,
        observation_date: date,
        watched_pairs: Sequence[
            tuple[ScreenerRunSnapshot | None, ScreenerRunSnapshot | None]
        ],
    ) -> ScreenerChangeList:
        """
        Compute aggregated per-instrument Added/Exited changes across screeners.

        Each tuple is ``(current_run, prior_same_spec_run)``.
        Honest status states:
        - ``waiting_close``: no current post-close run on ``observation_date``
        - ``no_comparable_prior``: current runs exist without a prior match
        - ``no_changes``: comparable pairs exist and added/exited set is empty
        - ``changes_found``: at least one added or exited instrument
        """
        watched_count = len(watched_pairs)
        if not any(cur is not None for cur, _ in watched_pairs):
            return ScreenerChangeList(
                observation_date=observation_date,
                status="waiting_close",
                items=(),
                comparable_screener_count=0,
                watched_screener_count=watched_count,
            )

        comparable_count = 0
        sources_by_iid: dict[int, list[ScreenerChangeSource]] = {}
        meta_by_iid: dict[int, ScreenerCandidate] = {}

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
            )
        if not sources_by_iid:
            return ScreenerChangeList(
                observation_date=observation_date,
                status="no_changes",
                items=(),
                comparable_screener_count=comparable_count,
                watched_screener_count=watched_count,
            )

        items = tuple(
            ScreenerChangeItem(
                instrument_id=iid,
                ts_code=meta_by_iid[iid].ts_code,
                name=meta_by_iid[iid].name,
                close=meta_by_iid[iid].close,
                sparkline_10d=meta_by_iid[iid].sparkline_10d,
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
        )

    def to_strategy_draft(
        self,
        spec: ScreenerSpec,
        *,
        strategy_id: str,
        now: datetime,
        name: str | None = None,
        description: str | None = None,
    ) -> StrategySpecV3:
        """Convert Screener v2 (Block 1+2) to a 5-block Draft with 0% loss."""
        resolved_allocation = AllocationRebalanceBlock(
            enter_rank=spec.alpha.top_k,
            exit_rank=max(spec.alpha.top_k, round(spec.alpha.top_k * 1.5)),
        )
        return StrategySpecV3(
            strategy_id=strategy_id,
            version=1,
            name=name or spec.name,
            description=(
                description
                if description is not None
                else (spec.description or f"Converted from screener {spec.screener_id}")
            ),
            universe=spec.universe,
            alpha=spec.alpha,
            regime=RegimeExitBlock(),
            allocation=resolved_allocation,
            execution=ExecutionAssumptionsBlock(),
            state="draft",
            source_screener_id=spec.screener_id,
            created_at=now,
            updated_at=now,
        )


def _build_run_id(screener_id: str, spec_hash: str, trade_date: date) -> str:
    digest = sha256(
        f"{screener_id}\x00{spec_hash}\x00{trade_date.isoformat()}".encode()
    ).hexdigest()[:16]
    return f"scr-run:{trade_date.isoformat()}:{digest}"
