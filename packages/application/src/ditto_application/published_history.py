"""Scope, complete sessions and visibility of daily facts in a bound publication."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

import polars as pl
from ditto_data.services.paid_rights import PaidRightsIssue
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.dividends import Distribution
from ditto_strategy.alpha.parameters import CandidateParameter
from pydantic import BaseModel, ConfigDict, JsonValue

from ditto_application.exceptions import AppBuilderError

ETF_CHART_SCOPE = "etf_market_chart"
ETF_BASIC_DATASET = "etf_basic"
ETF_NAV_DATASET = "etf_nav"
INDEX_WEIGHT_DATASET = "index_weight"
FINANCIAL_INDICATOR_DATASET = "fina_indicator"
FINANCIAL_STATEMENT_SCOPE = "financial_statements"
PLEDGE_RATIO_DATASET = "pledge_ratio"


@dataclass(frozen=True, slots=True)
class BacktestPublicationRequest:
    """Exact strategy and optional window to qualify without running a backtest."""

    strategy_id: str
    strategy_version: int
    data_version_id: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    historical_reconstruction: bool = True
    allow_experimental_data: bool = False
    candidate_parameters: tuple[CandidateParameter, ...] = ()
    preview: bool = False
    confirmed_window: tuple[date, date] | None = None

    def __post_init__(self) -> None:
        """Accept an interval or an undated publication lookup."""
        if (self.start_date is None) != (self.end_date is None) or (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise AppBuilderError("请填写完整且顺序正确的起止日期。")
        if self.confirmed_window is not None:
            first, last = self.confirmed_window
            if (
                self.data_version_id is None
                or self.start_date is None
                or self.end_date is None
                or not self.start_date <= first <= last <= self.end_date
            ):
                raise AppBuilderError("确认缩窗需要同一固定版本及原请求内的连续区间。")


@dataclass(frozen=True, slots=True)
class BacktestWindowSuggestion:
    """A fully checked shorter interval on the same verified calendar."""

    start_date: date
    end_date: date
    discarded_sessions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BacktestPublicationCoverage:
    """Readiness of one registered publication for that request."""

    data_version_id: str
    scope_key: str
    start_date: date | None
    end_date: date
    reason: str | None = None
    missing_datasets: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    alternatives: tuple[BacktestPublicationCoverage, ...] = ()
    rebalance_freq: str | None = None
    decision_dates: tuple[str, ...] = ()
    financial_coverage: tuple[dict[str, object], ...] = ()
    preview_only: bool = False
    effective_start_date: date | None = None
    effective_end_date: date | None = None
    warmup_sessions: int | None = None
    planned_trading_days: int | None = None
    suggested_window: BacktestWindowSuggestion | None = None
    discarded_sessions: tuple[str, ...] = ()

    @property
    def eligible(self) -> bool:
        """All checks for the requested preview or qualification passed."""
        return self.reason is None


class PreparedSourcePart(BaseModel):
    """Recipe and actual verified source reads of an independently selected window."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    recipe: str
    native_schema: str = ""
    sources: tuple[str, ...]


class LateCashClaim(BaseModel):
    """A disputed cash right first knowable after the registration close."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    instrument_id: int
    record_date: date
    visible_on: date
    source_snapshot_id: str


class PublishedHistoryScope(BaseModel):
    """Identity and event facts fixed alongside a canonical history publication."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    asset_class: Literal["stock", "etf"]
    source: str
    start: date
    end: date
    execution_start: date
    ticker_ids: dict[str, int]
    benchmark_ids: dict[str, int]
    members: tuple[str, ...]
    sample_pool: dict[str, JsonValue]
    roster: list[dict[str, JsonValue]]
    membership_intervals: list[dict[str, JsonValue]]
    sources: list[dict[str, JsonValue]]
    issuer_suspension_end_notices: dict[str, list[str]] = {}
    status_coverage: dict[str, str]
    preparation_parts: dict[str, PreparedSourcePart] = {}
    late_cash_claims: tuple[LateCashClaim, ...] = ()
    cash_dividends: tuple[Distribution, ...]
    share_conversions: tuple[ShareConversion, ...]
    paid_rights: tuple[PaidRightsIssue, ...] = ()


def publication_dataset_sources(
    sources: list[dict[str, JsonValue]],
) -> dict[str, set[str]]:
    """Group the publication's retained source identities by dataset."""
    result: dict[str, set[str]] = {}
    for row in sources:
        dataset, sid = row.get("dataset"), row.get("snapshot_id")
        if isinstance(dataset, str) and isinstance(sid, str):
            result.setdefault(dataset, set()).add(sid)
    return result


def open_trading_schedule(
    frame: pl.DataFrame | pl.LazyFrame, start: str, end: str
) -> pl.DataFrame:
    """Check every calendar day, including closures, before selecting sessions."""
    frame = frame.filter(
        pl.col("trade_date").is_between(
            date.fromisoformat(start), date.fromisoformat(end)
        )
    )
    if isinstance(frame, pl.LazyFrame):
        frame = frame.collect()
    if (
        frame["trade_date"].n_unique()
        != (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        or "is_open" not in frame.columns
        or not set(frame["is_open"].unique()).issubset({0, 1})
    ):
        raise AppBuilderError(f"incomplete frozen calendar: {start}..{end}")
    return (
        frame.filter(pl.col("is_open") == 1)
        .select(pl.col("trade_date").cast(pl.String))
        .sort("trade_date")
    )


def factor_dataset(asset_class: str) -> str:
    """Name the latest-projection adjustment factors of a market (ADR 0020)."""
    return "fund_adj" if asset_class == "etf" else "adj_factor"


def require_daily_identity(frame: pl.DataFrame) -> None:
    """A daily fact carries its session, knowledge date and receipt identity."""
    for column in ("trade_date", "knowledge_date", "source_snapshot_id"):
        if column not in frame.columns or frame[column].null_count():
            raise ValueError(f"canonical daily facts lack {column}")


def _session_close() -> pl.Expr:
    """The 15:00 Asia/Shanghai close of a session's own trade date."""
    return (
        (pl.col("trade_date").cast(pl.Date).cast(pl.Datetime) + pl.duration(hours=15))
        .dt.replace_time_zone("Asia/Shanghai")
        .dt.convert_time_zone("UTC")
    )


def _knowledge_time() -> pl.Expr:
    """Midnight Asia/Shanghai on a row's knowledge date."""
    return (
        pl.col("knowledge_date")
        .cast(pl.Date)
        .cast(pl.Datetime)
        .dt.replace_time_zone("Asia/Shanghai")
        .dt.convert_time_zone("UTC")
    )


def _knowledge_availability() -> pl.Expr:
    """Known at its knowledge date and never before its close."""
    return pl.max_horizontal(_knowledge_time(), _session_close())


def visible_daily_facts(frame: pl.DataFrame, cutoff: datetime) -> pl.DataFrame:
    """
    A daily fact is known at its knowledge date and never before its close.

    Receipt time is not part of visibility (ADR 0020): a row fetched later for an
    older session is still known at that session.
    """
    require_daily_identity(frame)
    return frame.with_columns(
        _knowledge_availability().alias("availability_time")
    ).filter(pl.col("availability_time") <= cutoff.astimezone(UTC))


def released_daily_facts(
    frame: pl.DataFrame, released_at: datetime, *, cutoff: datetime
) -> pl.DataFrame:
    """
    Sessions a release closed with, readable for the live chart and evening sizing.

    The live chart and the evening manual sizing read this way. The release
    stands in for the provider's next-day knowledge stamp, so an evening read
    shows the session the nightly release closed with and leaves out a session
    that had not closed when the release was built. A row stamped to be known
    later than the day after its session says it is not knowable yet; the
    release cannot vouch for it, so it keeps the knowledge clock and the
    reader's ``cutoff``. Signals, backtests, research and Paper execution keep
    the knowledge-date clock.
    """
    require_daily_identity(frame)
    session = pl.col("trade_date").cast(pl.Date)
    stamped_by_next_day = pl.col("knowledge_date").cast(
        pl.Date
    ) <= session + pl.duration(days=1)
    return frame.with_columns(
        pl.when(stamped_by_next_day)
        .then(_session_close())
        .otherwise(_knowledge_availability())
        .alias("availability_time")
    ).filter(
        pl.when(stamped_by_next_day)
        .then(pl.col("availability_time") <= released_at.astimezone(UTC))
        .otherwise(pl.col("availability_time") <= cutoff.astimezone(UTC))
    )
