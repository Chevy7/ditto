"""
Server-side selection fact assembly over Data Layer v2 + QueryClock.

Assembles per-instrument PIT factor scores, hard-filter facts (listing days,
suspension, ST status, limit state, 20-day average turnover), and industry
membership directly from Tier 1 Parquet Lake (:class:`LakeMarketReader`) and
Tier 2 SQLite Control Store (:class:`StateControlStore`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.historical_universe import (
    project_historical_universe_from_lake,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.factors.alpha import ALPHAS
from ditto_features.factors.spec import FactorSpec
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppProcessError
from ditto_application.factor_assembly import (
    MARKET_BAR_COLUMNS,
    resolve_factor_nodes,
)
from ditto_application.factor_assembly import (
    FactorAssemblyNode as _FactorNode,
)
from ditto_application.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_application.processes.selection.admission import FieldRequirement
from ditto_application.processes.selection.facade import (
    CreateSelectionRunRequest,
    SelectionFactorConditionDraft,
    SelectionFactorValueDraft,
    SelectionFactorWeightDraft,
    SelectionInstrumentDraft,
    StockSelectionSpecDraft,
    derive_limit_state,
    lake_universe_snapshot_id,
)

__all__ = [
    "AssembleSelectionFacts",
    "AssembleSelectionFactsRequest",
    "FactorRegistry",
    "resolve_factor_nodes",
    "validate_assembly_policy",
]

_PRICE_LEAVES = frozenset({"market.open", "market.high", "market.low", "market.close"})
_RESERVED_FACTOR_COLUMNS = frozenset(
    {
        *MARKET_BAR_COLUMNS,
        *MARKET_BAR_COLUMNS.values(),
        "instrument_id",
        "trade_date",
        "ts_code",
        "source",
        "pct_change",
    }
)
_ROTATION_ALGORITHM_VERSION = "industry-rotation-v1"
_LIVE_SKEW = timedelta(minutes=5)
_SESSION_CLOSE = time(15, 0)
_TURNOVER_WINDOW = 20
_CALENDAR_BUFFER_DAYS = 14
_SESSION_BUFFER = 5
_DEFAULT_LOOKBACK_DAYS = 400
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_FULL_MARKET_UNIVERSES = frozenset(
    {"csi_a_share", "all_a_shares", "full_a_share_history", "a_share_all"}
)

_STAR_LAUNCH = date(2019, 7, 22)
_CHINEXT_REFORM = date(2020, 8, 24)
_BJ_LAUNCH = date(2021, 11, 15)
_MAINBOARD_REFORM = date(2023, 4, 10)
_UNRESTRICTED_SESSIONS = 5
_BJ_UNRESTRICTED_SESSIONS = 1
_YOUNG_LISTING_CALENDAR_DAYS = 30
_BOARD_NO_LIMIT_RULES: tuple[tuple[tuple[str, ...], date, int], ...] = (
    (("4", "8", "92"), _BJ_LAUNCH, _BJ_UNRESTRICTED_SESSIONS),
    (("300", "301"), _CHINEXT_REFORM, _UNRESTRICTED_SESSIONS),
    (("688", "689"), _STAR_LAUNCH, _UNRESTRICTED_SESSIONS),
)


class FactorRegistry(Protocol):
    """Read governed factor definitions by id."""

    def get(self, factor_id: str) -> FactorSpec | None:
        """Return the registered factor spec or None."""
        ...


@dataclass(frozen=True, slots=True)
class AssembleSelectionFactsRequest:
    """Policy-only selection input; every fact is resolved server-side."""

    universe_id: str
    asset_kind: Literal["stock", "etf"]
    as_of: datetime
    spec_id: str
    spec_version: str
    top_k: int
    min_average_turnover: float
    min_listing_days: int
    factor_weights: tuple[SelectionFactorWeightDraft, ...]
    excluded_limit_states: tuple[Literal["normal", "limit_up", "limit_down"], ...] = (
        "limit_up",
        "limit_down",
    )
    factor_filter_groups: tuple[tuple[SelectionFactorConditionDraft, ...], ...] = ()
    knowledge_cutoff: datetime | None = None
    publication_cutoff: datetime | None = None
    seed: int = 0
    lookback_days: int = _DEFAULT_LOOKBACK_DAYS


def validate_assembly_policy(request: AssembleSelectionFactsRequest) -> None:
    """Mirror the strategy spec invariants before assembling facts."""
    names = [weight.name for weight in request.factor_weights]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise AppProcessError(
            "assembly factor weights contain duplicate names",
            details={
                "reason": "ASSEMBLY_FACTOR_DUPLICATE",
                "factor_ids": tuple(duplicates),
            },
        )
    total = sum(weight.weight for weight in request.factor_weights)
    if not math.isclose(total, 1.0, abs_tol=1e-12):
        raise AppProcessError(
            "assembly factor weights must sum to one",
            details={
                "reason": "ASSEMBLY_FACTOR_WEIGHT_TOTAL",
                "total": total,
            },
        )
    states = request.excluded_limit_states
    if "normal" in states or len(set(states)) != len(states):
        raise AppProcessError(
            "excluded limit states must be unique non-normal states",
            details={
                "reason": "ASSEMBLY_LIMIT_POLICY_INVALID",
                "excluded_limit_states": tuple(states),
            },
        )
    for position, group in enumerate(request.factor_filter_groups, start=1):
        if not group:
            raise AppProcessError(
                "assembly filter group must hold at least one condition",
                details={
                    "reason": "ASSEMBLY_FILTER_GROUP_EMPTY",
                    "group_position": position,
                },
            )
        for condition in group:
            if condition.operator not in ("gte", "lte"):
                raise AppProcessError(
                    "assembly condition operator must be gte or lte",
                    details={
                        "reason": "ASSEMBLY_CONDITION_OPERATOR_INVALID",
                        "factor_name": condition.factor_name,
                        "operator": condition.operator,
                    },
                )
            if (
                not math.isfinite(condition.value)
                or condition.value < 0
                or condition.value > 1
            ):
                raise AppProcessError(
                    "assembly condition value must be a unit-rank "
                    + "threshold in [0, 1]",
                    details={
                        "reason": "ASSEMBLY_CONDITION_VALUE_INVALID",
                        "factor_name": condition.factor_name,
                        "value": condition.value,
                    },
                )


class AssembleSelectionFacts:
    """Assemble one CreateSelectionRunRequest directly from Lake v2 + QueryClock."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        metadata: MetadataService,
        factors: FactorRegistry,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._lake_market = lake_market
        self._metadata = metadata
        self._factors = factors
        self._compiler = ExpressionCompiler()
        self._clock = clock or (lambda: datetime.now(UTC))

    def latest_complete_session(self) -> date:
        """Return latest committed ``equity_daily`` watermark business date."""
        latest = self._lake_market.latest_business_date("equity_daily")
        if latest is None:
            raise AppProcessError(
                "the live session lacks committed equity_daily watermark",
                details={"reason": "ASSEMBLY_SESSION_INCOMPLETE"},
            )
        return latest

    def default_as_of(self) -> datetime:
        """Return 15:00 Asia/Shanghai on the latest committed session."""
        return datetime.combine(
            self.latest_complete_session(), _SESSION_CLOSE, tzinfo=_SHANGHAI
        )

    def assemble(
        self, request: AssembleSelectionFactsRequest
    ) -> CreateSelectionRunRequest:
        """Resolve roster, bars, factors, and Lake v2 lineage for one policy request."""
        if request.asset_kind != "stock":
            raise AppProcessError(
                "server-side assembly currently supports the stock lane only",
                details={"reason": "ASSEMBLY_ASSET_KIND_UNSUPPORTED"},
            )
        if request.as_of.tzinfo is None:
            raise AppProcessError(
                "assembled selection as-of must carry a timezone",
                details={"reason": "ASSEMBLY_TIME_INVALID"},
            )
        session = self.latest_complete_session()
        knowledge, publication = self._resolve_cutoffs(request, session=session)
        validate_assembly_policy(request)

        query_clock = clock_from_cutoff(publication)
        as_of_date = request.as_of.astimezone(_SHANGHAI).date()
        roster_frame = self._resolve_roster(request, query_clock=query_clock)
        nodes = self._plan_factors(request)
        evaluation = self._load_bars(
            roster_frame=roster_frame,
            request=request,
            nodes=nodes,
            as_of_date=as_of_date,
            query_clock=query_clock,
        )
        cross_date = _cross_section_date(evaluation)
        roster_ids = [int(row["instrument_id"]) for row in roster_frame.to_dicts()]
        raw_cross = self._load_raw_cross(
            roster_ids=roster_ids,
            cross_date=cross_date,
            query_clock=query_clock,
        )
        industry_map = self._load_industry_map(query_clock=query_clock)
        instruments = self._project_instruments(
            roster_frame=roster_frame,
            evaluation=evaluation,
            nodes=nodes,
            as_of_date=as_of_date,
            cross_date=cross_date,
            raw_cross=raw_cross,
            industry_map=industry_map,
        )
        version_id = self._lake_market.version_id("equity_daily")
        universe_snapshot_id = lake_universe_snapshot_id(
            roster_frame,
            as_of=query_clock.as_of_date,
            phase=query_clock.phase,
            version_id=version_id,
        )
        return CreateSelectionRunRequest(
            as_of=request.as_of,
            knowledge_cutoff=knowledge,
            publication_cutoff=publication,
            rotation_source_snapshot_ids=(version_id,),
            market_context_feature_set_id=None,
            membership_version=version_id,
            rotation_algorithm_version=_ROTATION_ALGORITHM_VERSION,
            industries=(),
            rotation_missing_inputs=("industries",),
            universe_snapshot_id=universe_snapshot_id,
            selection_source_snapshot_ids=(version_id,),
            selection_spec=StockSelectionSpecDraft(
                spec_id=request.spec_id,
                spec_version=request.spec_version,
                top_k=request.top_k,
                min_average_turnover=request.min_average_turnover,
                min_listing_days=request.min_listing_days,
                factor_weights=request.factor_weights,
                excluded_limit_states=request.excluded_limit_states,
                filter_groups=request.factor_filter_groups,
            ),
            seed=request.seed,
            instruments=instruments,
            data_fields=_lake_data_fields(version_id, nodes),
            data_from=_claimed_from(evaluation),
            data_to=cross_date,
            universe_sources=None,
        )

    def _resolve_cutoffs(
        self, request: AssembleSelectionFactsRequest, *, session: date
    ) -> tuple[datetime, datetime]:
        now = self._clock()
        for declared in (request.knowledge_cutoff, request.publication_cutoff):
            if declared is not None and declared.tzinfo is None:
                raise AppProcessError(
                    "assembled selection cutoffs must carry a timezone",
                    details={"reason": "ASSEMBLY_CUTOFF_INVALID"},
                )
        if request.as_of > now + _LIVE_SKEW:
            raise AppProcessError(
                "future decision instants cannot use the live read model",
                details={"reason": "ASSEMBLY_TIME_INVALID"},
            )
        if request.as_of < datetime.combine(session, time(0, 0), tzinfo=_SHANGHAI):
            raise AppProcessError(
                "past instants cannot use the live read model; "
                + "use the retained replay lane",
                details={"reason": "ASSEMBLY_CUTOFF_BACKDATED"},
            )
        declared_knowledge = request.knowledge_cutoff
        if declared_knowledge is not None and declared_knowledge > now + _LIVE_SKEW:
            raise AppProcessError(
                "assembled selection cutoffs violate causal order",
                details={"reason": "ASSEMBLY_CUTOFF_INVALID"},
            )
        declared_publication = request.publication_cutoff
        if (
            declared_publication is not None
            and declared_knowledge is not None
            and declared_publication > declared_knowledge
        ):
            raise AppProcessError(
                "assembled selection cutoffs violate causal order",
                details={"reason": "ASSEMBLY_CUTOFF_INVALID"},
            )
        knowledge = min(declared_knowledge or now, now)
        publication = min(declared_publication or knowledge, knowledge)
        if knowledge < now - _LIVE_SKEW:
            raise AppProcessError(
                "past instants cannot use the live read model; "
                + "use the retained replay lane",
                details={"reason": "ASSEMBLY_CUTOFF_BACKDATED"},
            )
        if declared_publication is not None and publication < now - _LIVE_SKEW:
            raise AppProcessError(
                "backdated publication cutoffs cannot use the live read model",
                details={"reason": "ASSEMBLY_CUTOFF_BACKDATED"},
            )
        return knowledge, publication

    def _resolve_roster(
        self,
        request: AssembleSelectionFactsRequest,
        *,
        query_clock: QueryClock,
    ) -> pl.DataFrame:
        frame = project_historical_universe_from_lake(
            lake_query=self._lake_market.lake_query,
            control_store=self._lake_market.control_store,
            clock=query_clock,
            asset_class="stock",
        )
        if request.universe_id not in _FULL_MARKET_UNIVERSES:
            try:
                member_ids = self._metadata.universe.get_constituent_instrument_ids(
                    request.universe_id,
                    asof=query_clock.as_of_date.isoformat(),
                )
            except (RuntimeError, ValueError) as exc:
                raise AppProcessError(
                    "ASSEMBLY_UNIVERSE_EMPTY: failed to resolve custom universe "
                    + f"{request.universe_id!r}",
                    details={
                        "reason": "ASSEMBLY_UNIVERSE_EMPTY",
                        "universe_id": request.universe_id,
                    },
                ) from exc
            if not member_ids:
                raise AppProcessError(
                    "ASSEMBLY_UNIVERSE_EMPTY: custom universe "
                    + f"{request.universe_id!r} has no constituents",
                    details={
                        "reason": "ASSEMBLY_UNIVERSE_EMPTY",
                        "universe_id": request.universe_id,
                    },
                )
            frame = frame.filter(pl.col("instrument_id").is_in(member_ids))
        if frame.is_empty():
            raise AppProcessError(
                "assembled selection found no resolvable instruments",
                details={"reason": "ASSEMBLY_UNIVERSE_EMPTY"},
            )
        return frame

    def _plan_factors(
        self, request: AssembleSelectionFactsRequest
    ) -> tuple[_FactorNode, ...]:
        requested = {weight.name for weight in request.factor_weights}
        for group in request.factor_filter_groups:
            for condition in group:
                requested.add(condition.factor_name)
        return resolve_factor_nodes(self._factors.get, self._compiler, requested)

    def _lookback_start(
        self,
        *,
        max_lookback: int,
        request_lookback: int,
        as_of: date,
    ) -> date:
        needed = max_lookback + _SESSION_BUFFER
        approx_calendar = max(
            request_lookback,
            math.ceil(needed * 7 / 5) + _CALENDAR_BUFFER_DAYS,
        )
        fallback = as_of - timedelta(days=approx_calendar)
        requested_start = as_of - timedelta(days=request_lookback)
        try:
            sessions = self._lake_market.open_trading_dates(
                as_of - timedelta(days=approx_calendar * 2), as_of
            )
        except Exception:
            return fallback
        if not sessions:
            return fallback
        if len(sessions) >= needed:
            return min(requested_start, sessions[-needed])
        return min(fallback, requested_start, sessions[0])

    def _load_bars(
        self,
        *,
        roster_frame: pl.DataFrame,
        request: AssembleSelectionFactsRequest,
        nodes: tuple[_FactorNode, ...],
        as_of_date: date,
        query_clock: QueryClock,
    ) -> pl.DataFrame:
        roster_ids = [int(row["instrument_id"]) for row in roster_frame.to_dicts()]
        max_lookback = max(_TURNOVER_WINDOW, *(node.lookback for node in nodes))
        start = self._lookback_start(
            max_lookback=max_lookback,
            request_lookback=request.lookback_days,
            as_of=as_of_date,
        )
        needed_leaves = {
            leaf for node in nodes if node.requested for leaf in node.leaves
        }
        adj = (
            ALPHAS["momentum_1m"].price_adjustment
            if needed_leaves & _PRICE_LEAVES
            else "none"
        )
        frame = self._lake_market.bars(
            asset_class="stock",
            clock=query_clock,
            start=start,
            end=as_of_date,
            instrument_ids=roster_ids,
            adj=adj,
        )
        if frame.is_empty():
            raise AppProcessError(
                "assembled selection found no bars in the lookback window",
                details={"reason": "ASSEMBLY_BARS_MISSING"},
            )
        missing_leaves = sorted(
            leaf
            for leaf in needed_leaves
            if MARKET_BAR_COLUMNS[leaf] not in frame.columns
        )
        if missing_leaves:
            raise AppProcessError(
                "assembled selection bars cannot serve factor dependencies",
                details={
                    "reason": "ASSEMBLY_BARS_SCHEMA",
                    "dependencies": tuple(missing_leaves),
                },
            )
        evaluation = frame.sort(["instrument_id", "trade_date"])
        for leaf in sorted(needed_leaves):
            column = MARKET_BAR_COLUMNS[leaf]
            evaluation = evaluation.with_columns(
                pl.col(column).cast(pl.Float64).alias(leaf)
            )
        for node in nodes:
            if node.factor_id in _RESERVED_FACTOR_COLUMNS:
                raise AppProcessError(
                    "registered factor id collides with a bar column",
                    details={
                        "reason": "ASSEMBLY_FACTOR_COLUMN_CONFLICT",
                        "factor_id": node.factor_id,
                    },
                )
            evaluation = node.compiled.evaluate(evaluation, node.factor_id)
        return evaluation

    def _load_raw_cross(
        self,
        *,
        roster_ids: Sequence[int],
        cross_date: date,
        query_clock: QueryClock,
    ) -> Mapping[int, Mapping[str, object]]:
        frame = self._lake_market.bars(
            asset_class="stock",
            clock=query_clock,
            start=cross_date,
            end=cross_date,
            instrument_ids=roster_ids,
            adj="none",
        )
        if frame.is_empty():
            return {}
        rows = frame.filter(pl.col("trade_date") == pl.lit(cross_date))
        return {int(row["instrument_id"]): row for row in rows.to_dicts()}

    def _load_industry_map(self, *, query_clock: QueryClock) -> dict[int, str]:
        frame = self._lake_market.query_dataset(
            "ref_industry_member", clock=query_clock
        )
        if frame.is_empty() or "industry_code" not in frame.columns:
            return {}
        latest = frame.sort("effective_from").group_by("instrument_id").tail(1)
        return {
            int(row["instrument_id"]): str(row["industry_code"])
            for row in latest.to_dicts()
            if row.get("industry_code")
        }

    def _young_listing_sessions(
        self,
        roster_rows: Sequence[Mapping[str, object]],
        cross_date: date,
    ) -> list[date]:
        dates = {
            value
            for row in roster_rows
            if isinstance(value := row.get("list_date"), date)
            and (cross_date - value).days <= _YOUNG_LISTING_CALENDAR_DAYS
        }
        listing_dates = sorted(dates)
        if not listing_dates:
            return []
        try:
            return self._lake_market.open_trading_dates(listing_dates[0], cross_date)
        except Exception:
            return []

    def _project_instruments(
        self,
        *,
        roster_frame: pl.DataFrame,
        evaluation: pl.DataFrame,
        nodes: tuple[_FactorNode, ...],
        as_of_date: date,
        cross_date: date,
        raw_cross: Mapping[int, Mapping[str, object]],
        industry_map: Mapping[int, str],
    ) -> tuple[SelectionInstrumentDraft, ...]:
        roster_rows = roster_frame.to_dicts()
        roster_ids = [int(row["instrument_id"]) for row in roster_rows]
        names = self._metadata.instrument.get_stock_names(roster_ids)
        ipo_sessions = self._young_listing_sessions(roster_rows, cross_date)
        cross_section = evaluation.filter(pl.col("trade_date") == cross_date)
        cross = _unit_normalized(cross_section, nodes)
        cross_rows = {int(row["instrument_id"]): row for row in cross.to_dicts()}
        # Tier 1 Lake v2 `equity_daily.amount` is already in RMB yuan.
        turnover = {
            int(row["instrument_id"]): row["_average_turnover"]
            for row in evaluation.group_by("instrument_id")
            .agg(
                pl.when(
                    pl.col("amount")
                    .rolling_mean(window_size=_TURNOVER_WINDOW)
                    .last()
                    .is_finite()
                    & (
                        pl.col("amount")
                        .rolling_mean(window_size=_TURNOVER_WINDOW)
                        .last()
                        >= 0
                    )
                )
                .then(
                    pl.col("amount").rolling_mean(window_size=_TURNOVER_WINDOW).last()
                )
                .otherwise(None)
                .alias("_average_turnover")
            )
            .to_dicts()
        }
        drafts: list[SelectionInstrumentDraft] = []
        for row in roster_rows:
            instrument_id = int(row["instrument_id"])
            resolved_name = names.get(instrument_id)
            instrument_name = resolved_name or str(instrument_id)
            raw_row = raw_cross.get(instrument_id) or {}
            raw_is_st = raw_row.get("is_st")
            is_st: bool | None = (
                bool(raw_is_st)
                if isinstance(raw_is_st, bool)
                else ("ST" in resolved_name.upper() if resolved_name else None)
            )
            unrestricted = _in_unrestricted_window(
                raw_ticker=raw_row.get("ts_code"),
                list_date=row.get("list_date"),
                cross_date=cross_date,
                ipo_sessions=ipo_sessions,
            )
            bar_row = cross_rows.get(instrument_id)
            if bar_row is None:
                drafts.append(
                    SelectionInstrumentDraft(
                        instrument_id=InstrumentId(instrument_id),
                        instrument_name=instrument_name,
                        industry_id=industry_map.get(instrument_id),
                        factor_values=(),
                        average_turnover=None,
                        is_st=is_st,
                        is_suspended=bool(row["is_suspended"])
                        if row.get("is_suspended") is not None
                        else None,
                        listing_days=_listing_days(row.get("list_date"), as_of_date),
                        limit_state=None,
                        tracking_error=None,
                        declared_missing_inputs=("bars",),
                    )
                )
                continue
            missing_factors: list[str] = []
            values: list[SelectionFactorValueDraft] = []
            for node in nodes:
                if not node.requested:
                    continue
                raw = bar_row.get(node.factor_id)
                if raw is None or float(raw) != float(raw):
                    missing_factors.append(f"factor:{node.factor_id}")
                    continue
                values.append(
                    SelectionFactorValueDraft(name=node.factor_id, value=float(raw))
                )
            drafts.append(
                SelectionInstrumentDraft(
                    instrument_id=InstrumentId(instrument_id),
                    instrument_name=instrument_name,
                    industry_id=industry_map.get(instrument_id),
                    factor_values=tuple(values),
                    average_turnover=turnover.get(instrument_id),
                    is_st=is_st,
                    is_suspended=bool(row["is_suspended"])
                    if row.get("is_suspended") is not None
                    else None,
                    listing_days=_listing_days(row.get("list_date"), as_of_date),
                    limit_state=_resolve_limit_state(
                        raw_row=raw_row,
                        is_st=is_st,
                        unrestricted=unrestricted,
                    ),
                    tracking_error=None,
                    declared_missing_inputs=tuple(missing_factors),
                )
            )
        return tuple(drafts)


def _resolve_limit_state(
    *,
    raw_row: Mapping[str, object],
    is_st: bool | None,
    unrestricted: bool,
) -> Literal["normal", "limit_up", "limit_down"] | None:
    if unrestricted:
        return "normal"
    if raw_row.get("is_limit_up") is True:
        return "limit_up"
    if raw_row.get("is_limit_down") is True:
        return "limit_down"
    if raw_row.get("is_limit_up") is False and raw_row.get("is_limit_down") is False:
        return "normal"
    return _limit_state(
        source_ticker=raw_row.get("ts_code"),
        close=raw_row.get("close"),
        pre_close=raw_row.get("pre_close"),
        high=raw_row.get("high"),
        low=raw_row.get("low"),
        is_st=is_st,
        unrestricted=unrestricted,
    )


def _unit_normalized(
    cross: pl.DataFrame, nodes: tuple[_FactorNode, ...]
) -> pl.DataFrame:
    """Rank each requested factor cross-section into a (0, 1] unit score."""
    for node in nodes:
        if not node.requested:
            continue
        values = pl.col(node.factor_id).fill_nan(None)
        finite = pl.when(values.is_finite()).then(values).otherwise(None)
        cross = cross.with_columns(
            (finite.rank(method="average") / finite.count()).alias(node.factor_id)
        )
    return cross


def _cross_section_date(evaluation: pl.DataFrame) -> date:
    cross_date = evaluation["trade_date"].max()
    if not isinstance(cross_date, date):
        raise AppProcessError(
            "assembled selection bars carry no observable trade date",
            details={"reason": "ASSEMBLY_BARS_MISSING"},
        )
    return cross_date


def _listing_days(list_date: object, as_of_date: date) -> int | None:
    if not isinstance(list_date, date):
        return None
    return max(0, (as_of_date - list_date).days)


def _in_unrestricted_window(
    *,
    raw_ticker: object,
    list_date: object,
    cross_date: date,
    ipo_sessions: Sequence[date],
) -> bool:
    if not isinstance(list_date, date):
        return False
    sessions = _unrestricted_sessions(raw_ticker, list_date)
    if sessions is None or not ipo_sessions:
        return False
    count = len([value for value in ipo_sessions if list_date <= value <= cross_date])
    return 1 <= count <= sessions


def _unrestricted_sessions(source_ticker: object, list_date: date) -> int | None:
    if not isinstance(source_ticker, str):
        return None
    ticker = source_ticker.partition(".")[0]
    for prefixes, effective_from, sessions in _BOARD_NO_LIMIT_RULES:
        if ticker.startswith(prefixes):
            return sessions if list_date >= effective_from else None
    if list_date < _MAINBOARD_REFORM:
        return None
    return _UNRESTRICTED_SESSIONS


def _limit_state(
    *,
    source_ticker: object,
    close: object,
    pre_close: object,
    high: object,
    low: object,
    is_st: bool | None,
    unrestricted: bool,
) -> Literal["normal", "limit_up", "limit_down"] | None:
    if (
        not isinstance(close, (int, float))
        or not isinstance(pre_close, (int, float))
        or not isinstance(high, (int, float))
        or not isinstance(low, (int, float))
    ):
        return None
    prices = (float(close), float(pre_close), float(high), float(low))
    if not all(math.isfinite(value) for value in prices):
        return None
    if prices[1] <= 0 or not isinstance(source_ticker, str) or is_st is None:
        return None
    pct_change = (prices[0] / prices[1] - 1.0) * 100.0
    return derive_limit_state(
        source_ticker=source_ticker,
        pct_change=pct_change,
        close=prices[0],
        high=prices[2],
        low=prices[3],
        is_st=is_st,
        unrestricted=unrestricted,
    )


def _claimed_from(evaluation: pl.DataFrame) -> date | None:
    first_observed = evaluation["trade_date"].min()
    return first_observed if isinstance(first_observed, date) else None


def _lake_data_fields(
    version_id: str,
    nodes: tuple[_FactorNode, ...],
) -> tuple[FieldRequirement, ...]:
    fields: list[FieldRequirement] = []
    consumers = (
        "universe_snapshot_id",
        "membership_version",
        "instruments.instrument_id",
        "instruments.instrument_name",
        "instruments.industry_id",
        "instruments.is_st",
        "instruments.is_suspended",
        "instruments.listing_days",
        "instruments.average_turnover",
        "instruments.limit_state",
        *(
            f"instruments.factor_values.{node.factor_id}"
            for node in nodes
            if node.requested
        ),
    )
    for consumer in consumers:
        fields.append(FieldRequirement("equity_daily", "close", version_id, consumer))
    return tuple(fields)
