"""账户基线与 D 日市场事实到人工 sizing 上下文的适配。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite
from typing import Literal, Protocol, cast
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_execution.reality.ordinary_equity import RULES_OBSERVED_AT, CashEquityListing
from ditto_execution.reality.ordinary_etf import forward_etf_rules
from ditto_kernel.identity import InstrumentId
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_MIN_COMMISSION,
    InstrumentRules,
)

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.ordinary_market import (
    HistoricalRuleInputs,
    build_ordinary_rules,
)
from ditto_application.published_history import released_daily_facts
from ditto_application.queries.account import AccountBaselineReadModel
from ditto_application.queries.published_paper_inputs import (
    has_native_etf_price_limits,
    read_published_etf_price_limits,
)


class _AccountBaselineReader(Protocol):
    def get_latest(
        self,
        *,
        account_id: str,
        strategy_id: str,
        signal_date: str,
    ) -> AccountBaselineReadModel | None: ...


class _MarketCloseReader(Protocol):
    def find_bars(
        self,
        *,
        instrument_ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        allow_experimental_data: bool = False,
    ) -> pl.DataFrame: ...


@dataclass(frozen=True)
class ManualSizingContext:
    """SignalSnapshotProcess 可按标的提供的账户和行情上下文。"""

    nav: float
    current_quantity: int
    available_quantity: int
    cash_available: float
    reference_price: float | None
    lot_size: int = 100
    risk_quantity_limit: int | None = None
    commission_rate: float = DEFAULT_COMMISSION_RATE
    min_commission: float = DEFAULT_MIN_COMMISSION
    settlement_cycle: int = 1
    is_suspended: bool = False
    at_price_limit: bool = False
    is_limit_up: bool = False
    is_limit_down: bool = False
    is_risk_locked: bool = False
    tradability_reason: Literal["tradability_unverified"] | None = None
    current_weight: float | None = None
    instrument_rules: InstrumentRules | None = None
    intended_trade_date: str | None = None


@dataclass(frozen=True)
class ManualSizingContexts:
    """来自同一账户基线的 sizing 上下文及其显式身份。"""

    account_id: str
    sleeve_id: str
    contexts: dict[int, ManualSizingContext]


@dataclass(frozen=True)
class _MarketSizingFacts:
    reference_price: float | None
    is_suspended: bool
    at_price_limit: bool
    is_limit_up: bool
    is_limit_down: bool
    tradability_reason: Literal["tradability_unverified"] | None
    instrument_rules: InstrumentRules | None = None


@dataclass(frozen=True)
class ManualSizingQuery:
    """Account, fixed market input and explicit risk constraints for one sizing read."""

    account_id: str
    strategy_id: str
    signal_date: str
    instrument_ids: tuple[int, ...]
    allow_experimental_data: bool = False
    risk_locked_instruments: tuple[int, ...] = ()
    risk_quantity_limits: Mapping[int, int] | None = None
    data_version_id: str | None = None
    intended_trade_date: str | None = None
    knowledge_cutoff: datetime | None = None


class ManualSizingContextBuilder:
    """从账户基线、D 日收盘价与权威可交易性事实构建 sizing 上下文。"""

    def __init__(
        self,
        *,
        account_query: _AccountBaselineReader,
        market_query: _MarketCloseReader,
        canonical_data: CanonicalDataService | None = None,
    ) -> None:
        self._account_query = account_query
        self._market_query = market_query
        self._canonical_data = canonical_data

    def build(self, request: ManualSizingQuery) -> ManualSizingContexts:
        """
        读取完整基线与 D 日市场事实；无法证明可交易时保持阻塞。

        ``risk_quantity_limits`` 只接收权威风险策略显式产出的逐标的数量上限；
        strategy max-weight 等目标约束不在此处猜测或换算为数量上限。
        """
        if not request.account_id:
            raise AppProcessError("account_id is required for manual sizing")
        baseline = self._account_query.get_latest(
            account_id=request.account_id,
            strategy_id=request.strategy_id,
            signal_date=request.signal_date,
        )
        if baseline is None:
            baseline_key = ", ".join(
                (
                    f"account_id={request.account_id}",
                    f"strategy_id={request.strategy_id}",
                    f"signal_date={request.signal_date}",
                )
            )
            raise AppProcessError(
                f"Account baseline missing for {baseline_key}",
                code="ACCOUNT_BASELINE_MISSING",
                account_id=request.account_id,
                strategy_id=request.strategy_id,
                signal_date=request.signal_date,
            )

        account = baseline.account
        if (
            account.account_id != request.account_id
            or account.strategy_id != request.strategy_id
        ):
            raise AppProcessError("Account baseline identity does not match request")
        if not account.run_id:
            raise AppProcessError("Account baseline sleeve_id is missing")
        locked = {
            int(instrument_id) for instrument_id in request.risk_locked_instruments
        }
        quantity_limits = _validated_risk_quantity_limits(request.risk_quantity_limits)

        unique_instruments = tuple(
            sorted(
                set(request.instrument_ids).union(
                    position.instrument_id for position in baseline.positions
                )
            )
        )
        market_facts = self._load_market_facts(request, unique_instruments)
        positions = {
            position.instrument_id: position for position in baseline.positions
        }
        market_values: dict[int, float] = {}
        nav = account.total_value
        for instrument_id, position in positions.items():
            facts = market_facts.get(instrument_id)
            if position.quantity == 0:
                market_value = 0.0
            elif facts is None or facts.reference_price is None:
                raise AppProcessError(
                    f"holding valuation price missing: instrument_id={instrument_id}"
                )
            else:
                market_value = position.quantity * facts.reference_price
            market_values[instrument_id] = market_value
            # Preserve the complete baseline's cash and other value components;
            # this read never invents corporate-action cash or ledger events.
            nav += market_value - position.market_value
        contexts: dict[int, ManualSizingContext] = {}
        for instrument_id in unique_instruments:
            position = positions.get(instrument_id)
            market_value = market_values.get(instrument_id, 0.0)
            current_weight = market_value / nav if nav > 0 else 0.0
            facts = market_facts.get(
                instrument_id,
                _MarketSizingFacts(
                    reference_price=None,
                    is_suspended=False,
                    at_price_limit=False,
                    is_limit_up=False,
                    is_limit_down=False,
                    tradability_reason="tradability_unverified",
                ),
            )
            contexts[instrument_id] = ManualSizingContext(
                nav=nav,
                current_quantity=position.quantity if position is not None else 0,
                available_quantity=(
                    position.available_quantity if position is not None else 0
                ),
                cash_available=account.cash_available,
                reference_price=facts.reference_price,
                risk_quantity_limit=quantity_limits.get(instrument_id),
                is_suspended=facts.is_suspended,
                at_price_limit=facts.at_price_limit,
                is_limit_up=facts.is_limit_up,
                is_limit_down=facts.is_limit_down,
                is_risk_locked=instrument_id in locked,
                tradability_reason=facts.tradability_reason,
                current_weight=current_weight,
                instrument_rules=facts.instrument_rules,
                intended_trade_date=request.intended_trade_date,
            )
        return ManualSizingContexts(
            account_id=account.account_id,
            sleeve_id=account.run_id,
            contexts=contexts,
        )

    def _market_frame(
        self, request: ManualSizingQuery, instrument_ids: tuple[int, ...]
    ) -> tuple[pl.DataFrame, dict[InstrumentId, InstrumentRules]]:
        signal_date = request.signal_date
        data_version_id = request.data_version_id
        if data_version_id is not None:
            if self._canonical_data is None:
                raise AppProcessError("canonical sizing inputs are not configured")
            bound = self._canonical_data.bind(data_version_id)
            cutoff = _decision_cutoff(request)
            if bound.manifest.inputs.source_cutoff > cutoff:
                raise AppProcessError("sizing publication is future at decision cutoff")
            scope = bound.manifest.inputs.context
            asset = scope.get("asset_class")
            trade_date = request.intended_trade_date or signal_date
            if asset == "stock" and trade_date > RULES_OBSERVED_AT[:10]:
                raise AppProcessError(
                    f"manual sizing rule coverage ends {RULES_OBSERVED_AT[:10]}"
                )
            if asset not in {"stock", "etf"} or not (
                str(scope.get("execution_start"))
                <= signal_date
                <= str(scope.get("end"))
            ):
                raise AppProcessError("published execution does not cover sizing date")
            day = date.fromisoformat(signal_date)
            # The evening sizing reads the session the release closed with, so a
            # signal day's bar stamped for the next day is still priced tonight.
            rows = self._canonical_data.read(
                bound,
                f"{asset}_execution",
                CanonicalRead(start=day, end=day, instrument_ids=instrument_ids),
            )
            frame = released_daily_facts(
                rows, bound.manifest.inputs.source_cutoff, cutoff=cutoff
            ).select(rows.columns)
            if asset == "etf":
                native_limits = read_published_etf_price_limits(
                    self._canonical_data,
                    bound,
                    day,
                    cutoff.date(),
                    released_at=bound.manifest.inputs.source_cutoff,
                )
                verified = pl.Series(
                    [
                        has_native_etf_price_limits(
                            bound, row, native_limits.get(int(row["instrument_id"]))
                        )
                        for row in frame.iter_rows(named=True)
                    ],
                    dtype=pl.Boolean,
                )
                # Keep D valuation while price-limit eligibility fails closed.
                frame = frame.with_columns(
                    pl.when(verified).then(name).alias(name)
                    for name in ("limit_up", "limit_down", "pre_close")
                    if name in frame.columns
                )
            frame = frame.with_columns(
                (pl.col("close") == pl.col("limit_up")).alias("is_limit_up"),
                (pl.col("close") == pl.col("limit_down")).alias("is_limit_down"),
                pl.col("limit_up").alias("up_limit"),
                pl.col("limit_down").alias("down_limit"),
            )
            if asset == "stock":
                frame = frame.with_columns(
                    pl.col("is_limit_up", "is_limit_down").fill_null(False)
                )
            rules = self._published_rules(bound, request, instrument_ids, frame)
            return frame, rules
        else:
            return self._market_query.find_bars(
                instrument_ids=list(instrument_ids),
                start=signal_date,
                end=signal_date,
                allow_experimental_data=request.allow_experimental_data,
            ), {}

    def _published_rules(
        self,
        bound: BoundPublication,
        request: ManualSizingQuery,
        instrument_ids: tuple[int, ...],
        signal_frame: pl.DataFrame,
    ) -> dict[InstrumentId, InstrumentRules]:
        service = self._canonical_data
        if service is None:
            raise AppProcessError("canonical sizing inputs are not configured")
        scope = bound.manifest.inputs.context
        roster = scope.get("roster")
        if not isinstance(roster, list) or not all(
            isinstance(row, dict) for row in roster
        ):
            raise AppProcessError("published sizing lacks instrument identities")
        roster = cast("list[dict[str, object]]", roster)
        day = request.intended_trade_date or request.signal_date
        calendar = service.read(bound, "calendar")
        trading_days = (
            calendar.filter(pl.col("is_open"))["trade_date"].cast(pl.String).to_list()
        )
        if request.intended_trade_date is not None and (
            request.signal_date not in trading_days
            or trading_days[trading_days.index(request.signal_date) + 1 :][:1] != [day]
        ):
            raise AppProcessError(
                "sizing trade date must be the next published session"
            )
        if scope.get("asset_class") == "etf":
            reference = service.read(bound, "etf_reference").partition_by(
                "instrument_id", as_dict=True
            )
            definitions = {int(str(row["instrument_id"])): row for row in roster}
            result: dict[InstrumentId, InstrumentRules] = {}
            for iid in instrument_ids:
                record = definitions.get(iid)
                if record is None:
                    raise AppProcessError("published sizing lacks instrument identity")
                result[InstrumentId(iid)] = forward_etf_rules(
                    CashEquityListing(
                        instrument_id=InstrumentId(iid),
                        ticker=str(record["ticker"]),
                        asset_class="etf",
                        exchange=str(record["exchange"]),
                        list_date=str(record["list_date"]),
                        delist_date=str(record["delist_date"])
                        if record.get("delist_date")
                        else None,
                    ),
                    facts=reference.get((iid,), pl.DataFrame()).to_dicts(),
                    day=day,
                )
            return result
        status = signal_frame
        if day != request.signal_date:
            # The next session's risk-warning status must be declared by the
            # signal day; that session has no bar the release could vouch for.
            status = service.read(
                bound,
                "stock_status",
                CanonicalRead(
                    start=date.fromisoformat(day),
                    end=date.fromisoformat(day),
                    instrument_ids=instrument_ids,
                ),
            ).filter(pl.col("knowledge_date") <= _decision_cutoff(request).date())
        status = status.filter(pl.col("is_st").is_not_null())
        if sorted(status["instrument_id"].to_list()) != sorted(instrument_ids):
            raise AppProcessError(
                "published sizing lacks known trade-day risk-warning status"
            )
        rules = build_ordinary_rules(
            None,
            list(instrument_ids),
            asset_class="stock",
            commission_rate=DEFAULT_COMMISSION_RATE,
            period=(day, day),
            historical_inputs=HistoricalRuleInputs(
                roster,
                trading_days,
                status,
                source_cutoff=bound.manifest.inputs.source_cutoff,
            ),
        ).get_rules(day, [InstrumentId(iid) for iid in instrument_ids])
        if not set(signal_frame["instrument_id"].to_list()).issubset(rules):
            raise AppProcessError("published sizing lacks dated instrument rules")
        return rules

    def _load_market_facts(
        self, request: ManualSizingQuery, instrument_ids: tuple[int, ...]
    ) -> dict[int, _MarketSizingFacts]:
        if not instrument_ids:
            return {}
        signal_date = request.signal_date
        frame, rules = self._market_frame(request, instrument_ids)
        if frame.is_empty():
            return {}
        required_columns = {"instrument_id", "trade_date", "close"}
        if not required_columns.issubset(frame.columns):
            missing = sorted(required_columns.difference(frame.columns))
            raise AppProcessError(f"Market close response missing columns: {missing}")

        facts_by_instrument: dict[int, _MarketSizingFacts] = {}
        for row in frame.iter_rows(named=True):
            row_date = row["trade_date"]
            date_text = (
                row_date.isoformat()
                if hasattr(row_date, "isoformat")
                else str(row_date)
            )
            if date_text != signal_date:
                continue
            instrument_id = int(row["instrument_id"])
            instrument_rules = rules.get(InstrumentId(instrument_id))
            if instrument_id in facts_by_instrument:
                close_key = ", ".join(
                    (
                        f"instrument_id={instrument_id}",
                        f"signal_date={signal_date}",
                    )
                )
                raise AppProcessError(f"Duplicate market close for {close_key}")
            reference_price = _positive_number(row["close"])
            suspension_state = _optional_bool(row.get("is_suspended"))
            limit_up_state = _optional_bool(row.get("is_limit_up"))
            limit_down_state = _optional_bool(row.get("is_limit_down"))
            traded_volume = _nonnegative_number(row.get("volume"))
            traded_amount = _nonnegative_number(row.get("amount"))
            if suspension_state is None and (
                (traded_volume is not None and traded_volume > 0)
                or (traded_amount is not None and traded_amount > 0)
            ):
                suspension_state = False
            is_suspended = suspension_state is True
            is_limit_up = limit_up_state is True
            is_limit_down = limit_down_state is True
            limit_state_known = (
                limit_up_state is not None and limit_down_state is not None
            )
            up_limit = _positive_number(row.get("up_limit"))
            down_limit = _positive_number(row.get("down_limit"))
            if (
                reference_price is not None
                and up_limit is not None
                and down_limit is not None
            ):
                limit_state_known = True
                is_limit_up = is_limit_up or _matches_price_limit(
                    reference_price,
                    up_limit,
                )
                is_limit_down = is_limit_down or _matches_price_limit(
                    reference_price,
                    down_limit,
                )
            pre_close = _positive_number(row.get("pre_close"))
            if (
                reference_price is not None
                and not limit_state_known
                and pre_close is not None
            ):
                limit_state_known = True
                inferred_up, inferred_down = _a_share_fund_limit_sides(
                    close=reference_price,
                    pre_close=pre_close,
                )
                is_limit_up = is_limit_up or inferred_up
                is_limit_down = is_limit_down or inferred_down
            at_price_limit = is_limit_up or is_limit_down
            # Limit evidence says nothing about suspension.  Only an explicit
            # suspension flag or positive trading activity can establish that
            # dimension; otherwise even the normally permitted opposite-side
            # trade at a price limit must remain fail-closed.
            tradability_known = is_suspended or (
                suspension_state is not None
                and limit_state_known
                and row.get("execution_gap") != "unverified_price_limit"
            )
            facts_by_instrument[instrument_id] = _MarketSizingFacts(
                reference_price=reference_price,
                is_suspended=is_suspended,
                at_price_limit=at_price_limit,
                is_limit_up=is_limit_up,
                is_limit_down=is_limit_down,
                tradability_reason=(
                    None if tradability_known else "tradability_unverified"
                ),
                instrument_rules=instrument_rules,
            )
        return facts_by_instrument


def _decision_cutoff(request: ManualSizingQuery) -> datetime:
    day = date.fromisoformat(request.signal_date)
    zone = ZoneInfo("Asia/Shanghai")
    cutoff = request.knowledge_cutoff or datetime.combine(day, time.max, tzinfo=zone)
    if cutoff.utcoffset() is None:
        raise AppProcessError("sizing decision cutoff must be timezone-aware")
    cutoff = cutoff.astimezone(zone)
    if cutoff.date() != day or cutoff.time() < time(15):
        raise AppProcessError(
            "sizing decision cutoff must be after close on signal day"
        )
    return cutoff


def _validated_risk_quantity_limits(
    values: Mapping[int, int] | None,
) -> dict[int, int]:
    result: dict[int, int] = {}
    for raw_instrument_id, raw_limit in (values or {}).items():
        if not _is_non_negative_int(raw_instrument_id) or not _is_non_negative_int(
            raw_limit
        ):
            raise AppProcessError("risk quantity limits must be non-negative integers")
        result[int(raw_instrument_id)] = raw_limit
    return result


def _is_non_negative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _optional_bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _positive_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) and number > 0 else None


def _nonnegative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) and number >= 0 else None


def _matches_price_limit(close: float, limit: float) -> bool:
    return abs(close - limit) <= max(1e-8, abs(limit) * 1e-8)


def _a_share_fund_limit_sides(*, close: float, pre_close: float) -> tuple[bool, bool]:
    """Conservatively match the exchange fund upper/lower limit separately."""
    close_decimal = Decimal(str(close))
    pre_close_decimal = Decimal(str(pre_close))
    tick = Decimal("0.001")
    is_limit_up = False
    is_limit_down = False
    for ratio in (Decimal("0.10"), Decimal("0.20")):
        for direction in (Decimal("-1"), Decimal("1")):
            limit = (pre_close_decimal * (1 + direction * ratio)).quantize(
                tick,
                rounding=ROUND_HALF_UP,
            )
            if abs(close_decimal - limit) <= tick / 2:
                is_limit_up = is_limit_up or direction > 0
                is_limit_down = is_limit_down or direction < 0
    return is_limit_up, is_limit_down
