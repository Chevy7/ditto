"""
Observed cash-equity rules for limited historical research (#723, #753–#755).

Authority/effective dates: docs/evidence/ordinary-backtest-20261108/rules.md.
Stock history: docs/evidence/{mainboard-rules-753,chinext-rules-754,star-rules-755}.md.
These are reconstructed rules, never evidence of historical knowability.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from ditto_kernel.identity import InstrumentId as _InstrumentId
from ditto_kernel.trading import (
    FeeSchedule as _FeeSchedule,
)
from ditto_kernel.trading import (
    InstrumentDefinition as _InstrumentDefinition,
)
from ditto_kernel.trading import (
    InstrumentRules as _InstrumentRules,
)
from ditto_kernel.trading import (
    TradingRuleSet as _TradingRuleSet,
)

from ditto_execution.reality.price import round_to_tick

__all__ = [
    "MIN_ORDINARY_LISTED_DAYS",
    "RULES_EFFECTIVE_FROM",
    "RULES_OBSERVED_AT",
    "STOCK_HISTORY_RULES_OBSERVED_AT",
    "CashEquityListing",
    "ExecutionInputConflict",
    "cash_stock_board",
    "is_mainboard_stock",
    "ordinary_equity_rules",
    "ordinary_execution_fields",
    "stock_rule_history",
    "stock_trading_history",
]

RULES_OBSERVED_AT = "2026-11-08T06:22:22+00:00"
STOCK_HISTORY_RULES_OBSERVED_AT = "2026-11-18T10:57:18+00:00"
RULES_EFFECTIVE_FROM = "2023-08-28"
MIN_ORDINARY_LISTED_DAYS = 30
_A_SHARE_CODE_LENGTH = 6
_IPO_NO_LIMIT_SESSIONS = 5
_GROWTH_BOARD_BAND = 0.2

# Only the explicitly selected, verified ordinary-research instruments. This is
# deliberately not a classifier for arbitrary ETFs, STAR/BSE stocks or IPOs.
_COVERAGE = {
    ("stock", "SZSE", "000001"): 0.10,
    ("stock", "SZSE", "000333"): 0.10,
    ("stock", "SSE", "600000"): 0.10,
    ("stock", "SSE", "600036"): 0.10,
    ("stock", "SSE", "600519"): 0.10,
    ("etf", "SZSE", "159901"): 0.10,
    ("etf", "SZSE", "159915"): 0.20,
    ("etf", "SSE", "510050"): 0.10,
    ("etf", "SSE", "510300"): 0.10,
    ("etf", "SSE", "510500"): 0.10,
}


@dataclass(frozen=True)
class CashEquityListing:
    """Registry identity/lifecycle supplied by the application boundary."""

    instrument_id: _InstrumentId
    ticker: str
    asset_class: str
    exchange: str
    list_date: str
    delist_date: str | None


def is_mainboard_stock(asset_class: str, exchange: str, ticker: str) -> bool:
    """Main-board domestic A shares; exclude B shares, STAR, ChiNext and funds."""
    return (
        asset_class == "stock"
        and len(ticker) == _A_SHARE_CODE_LENGTH
        and ticker.isascii()
        and ticker.isdigit()
        and (
            (exchange == "SSE" and ticker.startswith(("600", "601", "603", "605")))
            or (
                exchange == "SZSE"
                and "000001" <= ticker <= "004999"
                and not "001001" <= ticker <= "001199"
            )
        )
    )


def cash_stock_board(asset_class: str, exchange: str, ticker: str) -> str | None:
    """Verified domestic stock code ranges; exclude CDRs and index identities."""
    if is_mainboard_stock(asset_class, exchange, ticker):
        return "main"
    if (
        asset_class == "stock"
        and exchange == "SZSE"
        and len(ticker) == _A_SHARE_CODE_LENGTH
        and ticker.isascii()
        and ticker.isdigit()
        and "300000" <= ticker <= "309799"
    ):
        return "chinext"
    if (
        asset_class == "stock"
        and exchange == "SSE"
        and len(ticker) == _A_SHARE_CODE_LENGTH
        and ticker.isascii()
        and ticker.isdigit()
        and ticker.startswith("688")
    ):
        return "star"
    if (
        asset_class == "stock"
        and exchange == "BSE"
        and len(ticker) == _A_SHARE_CODE_LENGTH
        and ticker.isascii()
        and ticker.isdigit()
        and ticker.startswith(("43", "83", "87", "920"))
    ):
        return "beijing"
    return None


def stock_rule_history(
    listing: CashEquityListing,
    *,
    commission_rate: float,
    start: str,
    end: str,
    trading_days: list[str],
    risk_warning: Mapping[str, bool] | None = None,
    delisting_first_session: str | None = None,
) -> tuple[_InstrumentRules, ...]:
    """Bind independent trading and fee effective dates to the same consumer."""
    if cash_stock_board(listing.asset_class, listing.exchange, listing.ticker) is None:
        raise ValueError(f"not a covered domestic A share: {listing.instrument_id}")
    base = ordinary_equity_rules(
        listing,
        commission_rate=commission_rate,
        start=start,
        end=end,
        historical_reconstruction=True,
    )
    trading = stock_trading_history(
        listing,
        start=start,
        end=end,
        trading_days=trading_days,
        risk_warning=risk_warning,
    )
    if delisting_first_session is not None and start <= delisting_first_session <= end:
        trading = _delisting_opening(
            listing, trading, trading_days, delisting_first_session, end
        )
    fees = _stock_fee_history(listing, commission_rate=commission_rate)
    dates = sorted({row.as_of_date for row in (*trading, *fees)})
    return tuple(
        (
            base[0],
            max(
                (row for row in trading if row.as_of_date <= day),
                key=lambda row: row.as_of_date,
            ),
            max(
                (row for row in fees if row.as_of_date <= day),
                key=lambda row: row.as_of_date,
            ),
        )
        for day in dates
        if trading[0].as_of_date <= day <= end
    )


def _stock_fee_history(
    listing: CashEquityListing, *, commission_rate: float
) -> tuple[_FeeSchedule, ...]:
    """CSDC charges excluding broker retention; assumptions in #757 evidence."""
    # Issuer statements establish these non-CNY-1 denominations for 2014–2015.
    nominal = {"601899": 0.1, "603993": 0.2}.get(listing.ticker, 1.0)
    early_shanghai = listing.exchange == "SSE"
    return tuple(
        _FeeSchedule(
            instrument_id=listing.instrument_id,
            as_of_date=day,
            commission_rate=commission_rate,
            min_commission=5.0,
            stamp_duty_rate=stamp,
            transfer_fee_rate=transfer,
            transfer_fee_per_share=per_share,
        )
        for day, stamp, transfer, per_share in [
            (
                "2014-01-01",
                0.001,
                0.0 if early_shanghai else 0.0000255,
                nominal * 0.0003 if early_shanghai else 0.0,
            ),
            (
                "2015-08-01",
                0.001,
                0.000025 if listing.exchange == "BSE" else 0.00002,
                0.0,
            ),
            ("2022-04-29", 0.001, 0.00001, 0.0),
            ("2023-08-28", 0.0005, 0.00001, 0.0),
        ]
    )


def _beijing_trading_history(
    listing: CashEquityListing,
    trading_days: list[str],
    end: str,
    statuses: Mapping[str, bool],
) -> tuple[_TradingRuleSet, ...]:
    """Use the dated exchange opening, IPO and delisting rules."""
    opening = "2021-11-15"
    listed = max(opening, listing.list_date)
    versions: dict[str, float | None] = {listed: 0.30}
    # First days announced by the issuers (documents and hashes in local-050 evidence).
    first_exit = {"920680": "2025-12-11", "920305": "2026-07-09"}.get(listing.ticker)
    for first in (listing.list_date, first_exit):
        if first is not None and opening <= first <= end and first in trading_days:
            versions[first] = None
            index = trading_days.index(first) + 1
            if index < len(trading_days):
                versions[trading_days[index]] = 0.30
    history: list[_TradingRuleSet] = []
    band: float | None = 0.30
    warned = False
    for day in sorted(versions.keys() | statuses.keys() | {"2026-08-31"}):
        if (
            day < listed
            or day > end
            or (listing.delist_date and day >= listing.delist_date)
        ):
            continue
        band = versions.get(day, band)
        warned = statuses.get(day, warned)
        if type(warned) is not bool:
            raise ValueError(
                f"unknown risk-warning status: {listing.instrument_id} {day}"
            )
        cap = 200_000 if warned and day >= "2026-08-31" else None
        if history and (band, cap) == (
            history[-1].price_limit_pct,
            history[-1].max_daily_buy_quantity,
        ):
            continue
        history.append(
            _TradingRuleSet(
                instrument_id=listing.instrument_id,
                as_of_date=day,
                settlement_cycle=1,
                fund_settlement_cycle=0,
                price_limit_pct=band,
                min_order_quantity=100,
                max_limit_order_quantity=1_000_000,
                max_market_order_quantity=1_000_000,
                order_types_supported=("market", "limit", "market_on_close")
                if band is not None
                else ("limit", "market_on_close"),
                call_auction_sessions=("09:15-09:25", "14:57-15:00"),
                max_daily_buy_quantity=cap,
            )
        )
    return tuple(history)


def stock_trading_history(
    listing: CashEquityListing,
    *,
    start: str,
    end: str,
    trading_days: list[str],
    risk_warning: Mapping[str, bool] | None = None,
) -> tuple[_TradingRuleSet, ...]:
    """Dated domestic stock trading rules; fee coverage is a separate requirement."""
    if cash_stock_board(listing.asset_class, listing.exchange, listing.ticker) is None:
        raise ValueError(f"not a covered domestic A share: {listing.instrument_id}")
    if not "2014-01-01" <= start <= end:
        raise ValueError("stock trading rules start on 2014-01-01")
    _validate_stock_calendar(listing, start, trading_days)
    board = cash_stock_board(listing.asset_class, listing.exchange, listing.ticker)
    if board == "beijing":
        return _beijing_trading_history(listing, trading_days, end, risk_warning or {})
    chinext, star = board == "chinext", board == "star"
    if star and (listing.list_date < "2019-07-22" or end < listing.list_date):
        raise ValueError("STAR history requires a listing on or after 2019-07-22")
    # These three already-delisting stocks retained the old mechanism throughout.
    legacy_exit = chinext and listing.ticker in {"300090", "300156", "300216"}
    registration = _registration_date(board)
    versions: dict[str, float | None] = {
        "2014-01-01": 0.1,
        "2014-06-13": 0.1,
        "2023-04-10": 0.1,
        "2026-07-06": 0.1,
    }
    if chinext and not legacy_exit:
        versions.update({"2020-08-24": 0.2, "2023-04-10": 0.2, "2026-07-06": 0.2})
    if listing.exchange == "SSE":
        versions["2018-08-20"] = 0.1
    if star:
        versions = {"2019-07-22": 0.2, "2023-04-10": 0.2, "2026-07-06": 0.2}
    _apply_ipo_exemption(versions, listing, trading_days)
    history: list[_TradingRuleSet] = []
    for effective, band in sorted(
        (day, band) for day, band in versions.items() if day <= end
    ):
        closing_auction = listing.exchange == "SZSE" or effective >= "2018-08-20"
        reformed_chinext = chinext and not legacy_exit and effective >= registration
        history.append(
            _TradingRuleSet(
                instrument_id=listing.instrument_id,
                as_of_date=effective,
                settlement_cycle=1,
                fund_settlement_cycle=0,
                price_limit_pct=band,
                order_types_supported=_stock_order_types(
                    listing.exchange, effective, band, closing_auction, star=star
                ),
                min_order_quantity=200 if star else 1,
                max_limit_order_quantity=100_000
                if star
                else (300_000 if reformed_chinext else 1_000_000),
                max_market_order_quantity=50_000
                if star
                else (150_000 if reformed_chinext else 1_000_000),
                call_auction_sessions=("09:15-09:25", "14:57-15:00")
                if closing_auction
                else ("09:15-09:25",),
            )
        )
    dated = _risk_warning_history(listing, history, risk_warning or {})
    return _share_reform_history(listing, dated, end)


def _delisting_opening(
    listing: CashEquityListing,
    dated: tuple[_TradingRuleSet, ...],
    trading_days: list[str],
    first: str,
    end: str,
) -> tuple[_TradingRuleSet, ...]:
    """Apply the certified opening terms for one trading session."""
    if first not in trading_days or not (
        listing.delist_date and listing.list_date < first < listing.delist_date
    ):
        raise ValueError(
            f"invalid delisting first session: {listing.instrument_id} {first}"
        )
    versions_by_date = {rule.as_of_date: rule for rule in dated}
    first_rule = max(
        (rule for rule in dated if rule.as_of_date <= first),
        key=lambda rule: rule.as_of_date,
    )
    versions_by_date[first] = replace(
        first_rule,
        as_of_date=first,
        price_limit_pct=None,
        delisting_first_session=True,
        order_types_supported=tuple(
            kind for kind in first_rule.order_types_supported if kind != "market"
        ),
    )
    after = next((day for day in trading_days if first < day <= end), None)
    if after is not None and after not in versions_by_date:
        versions_by_date[after] = replace(first_rule, as_of_date=after)
    return tuple(versions_by_date[day] for day in sorted(versions_by_date))


def _share_reform_history(
    listing: CashEquityListing, history: tuple[_TradingRuleSet, ...], end: str
) -> tuple[_TradingRuleSet, ...]:
    # Issuer-announced last S-share regime and first two post-reform sessions.
    # Evidence: local-050-baseline/vendor-anomalies-research.md.
    reforms = {
        ("SSE", "600182"): None,
        ("SSE", "600733"): ("2018-09-27", "2018-09-28"),
        ("SSE", "600610"): ("2014-11-25", "2014-11-26"),
        ("SZSE", "000670"): ("2014-07-15", "2014-07-16"),
    }
    identity = listing.exchange, listing.ticker
    if identity not in reforms:
        return history
    reform = reforms[identity]
    changes = {rule.as_of_date: rule for rule in history}
    base = history[0]
    result: list[_TradingRuleSet] = []
    for day in sorted(changes.keys() | set(reform or ())):
        if day > end:
            break
        base = changes.get(day, base)
        if reform and day >= reform[1]:
            result.append(replace(base, as_of_date=day))
            continue
        resuming = reform is not None and day == reform[0]
        result.append(
            replace(
                base,
                as_of_date=day,
                share_reform_rule=True,
                price_limit_pct=None if resuming else 0.05,
                order_types_supported=tuple(
                    kind
                    for kind in base.order_types_supported
                    if not resuming or kind != "market"
                ),
            )
        )
    return tuple(result)


def _risk_warning_history(
    listing: CashEquityListing,
    history: list[_TradingRuleSet],
    statuses: Mapping[str, bool],
) -> tuple[_TradingRuleSet, ...]:
    """Overlay actual dated ST transitions without carrying a future status back."""
    versions = {rule.as_of_date: rule for rule in history}
    base_dates = set(versions)
    previous = False
    for day, warned in sorted(statuses.items()):
        if day < history[0].as_of_date:
            continue
        if type(warned) is not bool:
            raise ValueError(
                f"unknown risk-warning status: {listing.instrument_id} {day}"
            )
        base = max(
            (rule for rule in history if rule.as_of_date <= day),
            key=lambda rule: rule.as_of_date,
        )
        if warned:
            main = (
                cash_stock_board(listing.asset_class, listing.exchange, listing.ticker)
                == "main"
            )
            if not main and base.price_limit_pct != _GROWTH_BOARD_BAND:
                raise ValueError(
                    "unverified risk-warning rule/status: "
                    + f"{listing.instrument_id} {day}"
                )
            capped = (listing.exchange == "SSE" and (main or day >= "2020-12-31")) or (
                listing.exchange == "SZSE" and day >= "2021-05-17"
            )
            versions[day] = replace(
                base,
                as_of_date=day,
                price_limit_pct=(0.05 if day < "2026-07-06" else 0.1) if main else 0.2,
                order_types_supported=("limit",)
                if main and listing.exchange == "SSE"
                else base.order_types_supported,
                max_daily_buy_quantity=500_000 if capped else None,
            )
        elif previous:
            versions[day] = replace(base, as_of_date=day)
        previous = warned
    result: list[_TradingRuleSet] = []
    for day in sorted(versions):
        rule = versions[day]
        if (
            day in base_dates
            or not result
            or replace(result[-1], as_of_date=day) != rule
        ):
            result.append(rule)
    return tuple(result)


def _apply_ipo_exemption(
    versions: dict[str, float | None],
    listing: CashEquityListing,
    trading_days: list[str],
) -> None:
    if listing.list_date < trading_days[0]:
        return
    sessions = [day for day in trading_days if day >= listing.list_date]
    registration = _registration_date(
        cash_stock_board(listing.asset_class, listing.exchange, listing.ticker)
    )
    initial_sessions = (
        _IPO_NO_LIMIT_SESSIONS if listing.list_date >= registration else 1
    )
    if len(sessions) > initial_sessions:
        first_banded = sessions[initial_sessions]
        if first_banded < min(versions):
            return
        versions[first_banded] = max(
            ((day, band) for day, band in versions.items() if day <= first_banded),
            key=lambda item: item[0],
        )[1]
    versions[listing.list_date] = None
    for effective in list(versions):
        if (
            listing.list_date < effective
            and sum(day < effective for day in sessions) < initial_sessions
        ):
            versions[effective] = None


def _stock_order_types(
    exchange: str,
    effective: str,
    band: float | None,
    closing_auction: bool,
    *,
    star: bool,
) -> tuple[str, ...]:
    """STAR and SSE registration-era rules allow market orders without a daily band."""
    order_types = ["limit"]
    if band is not None or star or (exchange == "SSE" and effective >= "2023-04-10"):
        order_types.insert(0, "market")
    if closing_auction:
        order_types.append("market_on_close")
    return tuple(order_types)


def _validate_stock_calendar(
    listing: CashEquityListing, start: str, trading_days: list[str]
) -> None:
    if not trading_days or trading_days != sorted(set(trading_days)):
        raise ValueError("stock rules require a sorted, unique trading calendar")
    for day in trading_days:
        date.fromisoformat(day)
    if listing.list_date >= trading_days[0] and listing.list_date not in trading_days:
        raise ValueError(
            f"listing date is not a verified trading session: {listing.instrument_id}"
        )
    if (
        listing.list_date < trading_days[0]
        and sum(day < start for day in trading_days) < _IPO_NO_LIMIT_SESSIONS
    ):
        raise ValueError("stock calendar must retain five prior trading sessions")


def ordinary_equity_rules(
    listing: CashEquityListing,
    *,
    commission_rate: float,
    start: str,
    end: str,
    historical_reconstruction: bool = False,
) -> _InstrumentRules:
    """Reject unknown coverage/exit periods; retain seed commission assumptions."""
    key = (listing.asset_class, listing.exchange, listing.ticker)
    board = cash_stock_board(*key)
    historical_stock = historical_reconstruction and board is not None
    if key not in _COVERAGE and not historical_stock:
        raise ValueError(f"missing ordinary asset rule: {listing.instrument_id} {key}")
    if historical_reconstruction and listing.asset_class == "etf":
        raise ValueError("ETF history requires retained dated declarations")
    effective_from = "2014-01-01" if historical_stock else RULES_EFFECTIVE_FROM
    # The dated historical rules remain effective until superseded by an exchange
    # notice. Callers supply the frozen calendar, status and actual price limits.
    if not effective_from <= start <= end or (
        not historical_stock and end > RULES_OBSERVED_AT[:10]
    ):
        raise ValueError(f"ordinary rule coverage begins {effective_from}")
    if not historical_stock and (
        (date.fromisoformat(start) - date.fromisoformat(listing.list_date)).days
        < MIN_ORDINARY_LISTED_DAYS
        or (listing.delist_date is not None and listing.delist_date <= end)
    ):
        # Live paths still refuse an unresolved exit valuation outright. A
        # frozen historical run instead keeps the position at the last
        # verified quote after the roster's delist_date (#763): no quote is
        # required, no order fills, and no liquidation is invented.
        raise ValueError(
            "unresolved listing/exit valuation for "
            + f"{listing.instrument_id}; refuse liquidation or dropping held positions"
        )
    if not isfinite(commission_rate) or commission_rate < 0:
        raise ValueError("commission_rate must be finite and non-negative")
    stock = listing.asset_class == "stock"
    iid = listing.instrument_id
    return (
        _InstrumentDefinition(
            instrument_id=iid,
            asset_class=listing.asset_class,
            exchange={"SSE": "XSHG", "SZSE": "XSHE", "BSE": "XBSE"}[listing.exchange],
            currency="CNY",
            tick_size=0.01 if stock else 0.001,
            lot_size=1 if board in {"star", "beijing"} else 100,
            multiplier=1.0,
            board_segment=(board or "main") if stock else "domestic_equity_etf",
            lifecycle_state="normal",
            ipo_date=listing.list_date,
            delisting_date=listing.delist_date,
        ),
        _TradingRuleSet(
            instrument_id=iid,
            as_of_date=effective_from,
            settlement_cycle=1,
            fund_settlement_cycle=0,
            price_limit_pct=0.10 if historical_stock else _COVERAGE[key],
            order_types_supported=("market", "limit", "market_on_close"),
            call_auction_sessions=("09:15-09:25", "14:57-15:00"),
        ),
        max(
            (
                fee
                for fee in _stock_fee_history(listing, commission_rate=commission_rate)
                if fee.as_of_date <= start
            ),
            key=lambda fee: fee.as_of_date,
        )
        if stock
        else _FeeSchedule(
            instrument_id=iid,
            as_of_date=effective_from,
            commission_rate=commission_rate,
            min_commission=5.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        ),
    )


# Source factor precision: stock adj_factor keeps three decimals, fund_adj four.
_STOCK_ADJ_FACTOR_QUANTUM = 0.001
_ETF_ADJ_FACTOR_QUANTUM = 0.0001


def _cash_factor_matches(
    row: Mapping[str, object],
    cash: float | None,
    shares: float,
    tick: float,
    factor_quantum: float,
    *,
    require_observed_reference: bool = False,
) -> bool:
    """Reconcile independently declared cash against the rounded ex reference."""
    close, previous, current = (
        row.get(k) for k in ("_previous_close", "_previous_adj", "adj_factor")
    )
    if not (
        cash is not None
        and isfinite(cash)
        and cash >= 0
        and isfinite(shares)
        and shares >= 0
        and cash + shares > 0
        and isinstance(close, (int, float))
        and isfinite(close)
        and close > cash
        and isinstance(previous, (int, float))
        and isfinite(previous)
        and previous > 0
        and isinstance(current, (int, float))
        and isfinite(current)
        and current > 0
    ):
        return False
    reference = round_to_tick(
        (Decimal(str(close)) - Decimal(str(cash))) / (1 + Decimal(str(shares))), tick
    )
    if reference <= 0 or (
        require_observed_reference and row.get("pre_close") != reference
    ):
        return False
    ratio = close / reference
    # Bound both input roundings at the source precision: adj_factor has
    # three decimal places, fund_adj four. Never infer the event from factors.
    tolerance = factor_quantum * (1 + ratio) / 2
    return abs(current - previous * ratio) <= tolerance


def _conversion_factor_matches(
    row: Mapping[str, object],
    conversion_ratio: float,
    factor_quantum: float,
    factor_drift_quanta: int = 0,
) -> bool:
    """
    Reconcile a declared share conversion against the factor jump.

    The declared ratio is the authority; the fund_adj jump only verifies it
    within the source's four-decimal precision. Never the reverse. A
    declaration may carry ``factor_drift_quanta`` (票 local-003) for verified events
    whose provider factor sequence itself embeds rounding drift — each
    declared quantum widens the envelope by exactly one source quantum, so
    an undeclared declaration keeps the strict half-quantum-per-side bound.
    """
    previous, current = row.get("_previous_adj"), row.get("adj_factor")
    if not (
        isfinite(conversion_ratio)
        and conversion_ratio > 0
        and conversion_ratio != 1
        and type(factor_drift_quanta) is int
        and factor_drift_quanta >= 0
        and isinstance(previous, (int, float))
        and isfinite(previous)
        and previous > 0
        and isinstance(current, (int, float))
        and isfinite(current)
        and current > 0
    ):
        return False
    tolerance = (
        factor_quantum * (1 + conversion_ratio) / 2
        + factor_drift_quanta * factor_quantum
    )
    return abs(current - previous * conversion_ratio) <= tolerance


class ExecutionInputConflict(ValueError):
    """A security session where retained execution facts contradict each other."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ExecutionDistribution:
    """Holder amounts and any distinct issuer-verified exchange formula."""

    cash_per_share: float
    shares_per_share: float = 0.0
    exchange_reference: tuple[float, float] | float | None = None


def _distribution_factor_matches(
    row: Mapping[str, object],
    distribution: ExecutionDistribution,
    definition: _InstrumentDefinition,
    factor_quantum: float,
) -> bool:
    quote_reference = distribution.exchange_reference
    if quote_reference is None:
        return _cash_factor_matches(
            row,
            distribution.cash_per_share,
            distribution.shares_per_share,
            definition.tick_size,
            factor_quantum,
        )
    if not (
        definition.asset_class == "stock"
        and row.get("is_suspended") is False
        and row.get("is_valuation_only") is False
        and all(
            isinstance(value, (float, int)) and isfinite(value) and value > 0
            for value in (row.get("volume"), row.get("amount"))
        )
    ):
        return False
    if isinstance(quote_reference, (float, int)):
        previous_close = row.get("_previous_close")
        return (
            distribution.cash_per_share == 0
            and distribution.shares_per_share == 0
            and isinstance(previous_close, (int, float))
            and isfinite(quote_reference)
            and quote_reference > 0
            and row.get("pre_close") == quote_reference
            and _conversion_factor_matches(
                row, previous_close / quote_reference, factor_quantum
            )
        )
    cash, shares = quote_reference
    return _cash_factor_matches(
        row,
        cash,
        shares,
        definition.tick_size,
        factor_quantum,
        require_observed_reference=True,
    )


def ordinary_execution_fields(
    row: Mapping[str, object],
    rules: _InstrumentRules,
    *,
    start_date: str,
    distribution: ExecutionDistribution | None = None,
    conversion_ratio: float = 0.0,
    factor_drift_quanta: int = 0,
) -> dict[str, float | bool | None]:
    """Validate daily execution state and derive verified ETF price bands."""
    definition, rule, _ = rules
    iid, day = definition.instrument_id, str(row["trade_date"])
    cash_dividend = distribution.cash_per_share if distribution else None
    share_ratio = distribution.shares_per_share if distribution else 0.0
    stock_reference_terms = distribution.exchange_reference if distribution else None
    factor_quantum = (
        _STOCK_ADJ_FACTOR_QUANTUM
        if definition.asset_class == "stock"
        else _ETF_ADJ_FACTOR_QUANTUM
    )
    # ETF-only: share conversions are declared fund events; stocks keep the
    # dividend/share-distribution accounting of #759/#760.
    conversion_explains = (
        definition.asset_class != "stock"
        and conversion_ratio != 0
        and _conversion_factor_matches(
            row, conversion_ratio, factor_quantum, factor_drift_quanta
        )
    )
    previous_close = row.get("_previous_close")
    previous_factor = row.get("_previous_adj")
    reviewed_halt_revision = (
        previous_factor is not None
        and row.get("valuation_prior_factor_for_revision") == previous_factor
        and row.get("is_suspended") is True
        and row.get("is_valuation_only") is True
        and row.get("volume") == 0
        and row.get("close") == previous_close
    )
    issuer_reference = row.get("pre_close")
    reference_explains = (
        bool(row.get("issuer_reference_source_snapshot_id"))
        and isinstance(issuer_reference, (int, float))
        and issuer_reference > 0
        and definition.asset_class == "stock"
        and row.get("is_suspended") is True
        and row.get("volume") == 0
        and cash_dividend is None
        and isinstance(previous_close, (int, float))
        and _conversion_factor_matches(
            row, previous_close / issuer_reference, factor_quantum
        )
    )
    if (
        day >= start_date
        and (previous_factor is not None or stock_reference_terms is not None)
        and (
            cash_dividend is not None
            or stock_reference_terms is not None
            or conversion_ratio != 0
            or (row.get("adj_factor") != previous_factor and not reviewed_halt_revision)
        )
        and not (
            (definition.asset_class == "stock" or share_ratio == 0)
            and (
                (
                    distribution is not None
                    and _distribution_factor_matches(
                        row, distribution, definition, factor_quantum
                    )
                )
                or conversion_explains
                or reference_explains
            )
        )
    ):
        message = f"corporate action requires cash/share accounting: {iid} {day}"
        raise (
            ExecutionInputConflict("unverified_corporate_action", message)
            if definition.asset_class == "stock"
            else ValueError(message)
        )
    if definition.asset_class == "stock":
        return stock_execution_bounds(row, rules)
    # Recorded turnover proves trading occurred, and a published zero-volume
    # row with its carried close is an exchange fact. Missing rows stay
    # missing: absence cannot prove a halt either.
    volume, previous = row.get("volume"), row.get("pre_close")
    if not isinstance(volume, (int, float)) or not isfinite(volume) or volume < 0:
        raise ValueError(f"unknown ETF suspension/valuation: {iid} {day}")
    if (
        not isinstance(previous, (int, float))
        or not isfinite(previous)
        or previous <= 0
        or rule.price_limit_pct is None
    ):
        raise ValueError(f"missing ETF limit inputs: {iid} {day}")
    if day >= start_date and cash_dividend is not None:
        close = row.get("_previous_close")
        if (
            not isinstance(close, (int, float))
            or not isfinite(close)
            or previous
            != round_to_tick(
                Decimal(str(close)) - Decimal(str(cash_dividend)), definition.tick_size
            )
        ):
            raise ValueError(f"unverified ETF ex reference: {iid} {day}")
    if day >= start_date and conversion_ratio != 0:
        close = row.get("_previous_close")
        if (
            not isinstance(close, (int, float))
            or not isfinite(close)
            or close <= 0
            or previous
            != round_to_tick(
                Decimal(str(close)) / Decimal(str(conversion_ratio)),
                definition.tick_size,
            )
        ):
            raise ValueError(f"unverified ETF conversion reference: {iid} {day}")
    if volume == 0:
        return {
            "limit_up": None,
            "limit_down": None,
            "is_suspended": (
                row.get("is_valuation_only") is True and row.get("is_suspended") is True
            ),
        }
    return _etf_execution_bounds(row, definition, previous, rule.price_limit_pct)


def _etf_execution_bounds(
    row: Mapping[str, object],
    definition: _InstrumentDefinition,
    previous: float,
    percentage: float,
) -> dict[str, float | bool | None]:
    expected = _price_limit_bounds(previous, percentage, definition)
    native = row.get("limit_source_snapshot_id") is not None
    quoted = (row.get(field) for field in ("open", "high", "low", "close"))
    lower, upper = expected["limit_down"], expected["limit_up"]
    if (
        native and any(row.get(name) != value for name, value in expected.items())
    ) or any(
        isinstance(price, (int, float)) and not lower <= price <= upper
        for price in quoted
    ):
        raise ExecutionInputConflict(
            "unverified_price_limit",
            "ETF price limits conflict with dated rule or quotes: "
            + f"{definition.instrument_id} {row['trade_date']}",
        )
    return {"is_suspended": False} if native else {**expected, "is_suspended": False}


def stock_execution_bounds(
    row: Mapping[str, object], rules: _InstrumentRules
) -> dict[str, float | bool | None]:
    """Check stock status and dated price bands independently of distributions."""
    definition, rule, _ = rules
    iid, day = definition.instrument_id, str(row["trade_date"])
    status_source = row.get("status_source_snapshot_id")
    issuer_mark = (
        row.get("_verified_issuer_status") is True
        and row.get("is_st") is None
        and row.get("is_suspended") is True
        and row.get("is_valuation_only") is True
        and row.get("volume") == 0
        and row.get("amount") == 0
        and isinstance(status_source, str)
        and status_source.startswith("cninfo:issuer-disclosure:sha256:")
    )
    if (type(row.get("is_st")) is not bool and not issuer_mark) or type(
        row.get("is_suspended")
    ) is not bool:
        raise ValueError(f"unverified risk-warning rule/status: {iid} {day}")
    expected_st_band = (
        (0.05 if day < "2026-07-06" else 0.1)
        if definition.board_segment == "main"
        else _GROWTH_BOARD_BAND
    )
    expected_st_band = {"beijing": 0.30}.get(definition.board_segment, expected_st_band)
    beijing_exempt = (
        definition.board_segment == "beijing" and rule.price_limit_pct is None
    )
    delisting_exempt = rule.delisting_first_session and rule.as_of_date == day
    if (
        row.get("is_st")
        and not (beijing_exempt or rule.share_reform_rule or delisting_exempt)
        and rule.price_limit_pct != expected_st_band
    ):
        raise ValueError(f"unverified risk-warning rule/status: {iid} {day}")
    if (
        row["is_suspended"]
        or beijing_exempt
        or delisting_exempt
        or (rule.share_reform_rule and rule.price_limit_pct is None)
    ):
        return {"limit_up": None, "limit_down": None}
    registration = _registration_date(definition.board_segment)
    if rule.price_limit_pct is None and (definition.ipo_date or "") >= registration:
        # The verified listing calendar/rule proves the exemption. A missing
        # or extreme vendor price must never independently grant this state.
        return {"limit_up": None, "limit_down": None}
    if rule.price_limit_pct is None:
        return {}  # Legacy IPO first-day asymmetric provider bands remain required.
    previous = row.get("pre_close")
    if (
        not isinstance(previous, (int, float))
        or not isfinite(previous)
        or previous <= 0
    ):
        raise ValueError(f"missing stock previous close: {iid} {day}")
    expected = _price_limit_bounds(previous, rule.price_limit_pct, definition)
    for name, value in expected.items():
        if row.get(name) != value:
            raise ExecutionInputConflict(
                "unverified_price_limit",
                f"stock price band disagrees with dated rule: {iid} {day} {name}",
            )
    return {}


def _price_limit_bounds(
    previous: float, percentage: float, definition: _InstrumentDefinition
) -> dict[str, float]:
    band = Decimal(str(percentage))
    bounds: dict[str, float] = {}
    for name, direction in (("limit_up", 1), ("limit_down", -1)):
        value = _band_tick(previous, band, direction, definition)
        if value == previous:
            value = round_to_tick(
                Decimal(str(previous)) + direction * Decimal(str(definition.tick_size)),
                definition.tick_size,
            )
        bounds[name] = max(definition.tick_size, value)
    return bounds


def _band_tick(
    previous: float, band: Decimal, direction: int, definition: _InstrumentDefinition
) -> float:
    raw = Decimal(str(previous)) * (1 + direction * band)
    if definition.board_segment == "beijing":
        return float(
            raw.quantize(
                Decimal(str(definition.tick_size)),
                rounding=ROUND_FLOOR if direction > 0 else ROUND_CEILING,
            )
        )
    return round_to_tick(raw, definition.tick_size)


def _registration_date(board: str | None) -> str:
    return {"star": "2019-07-22", "chinext": "2020-08-24"}.get(
        board or "", "2023-04-10"
    )
