"""One published ETF market input for forward Paper valuation and execution."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_execution.reality.ordinary_equity import CashEquityListing
from ditto_execution.reality.ordinary_etf import etf_rule_history
from ditto_kernel.identity import InstrumentId

from ditto_application.paper_contracts import (
    PaperInstrumentRulesInput,
    PaperMarketSnapshotInput,
)


class PublishedPaperInputs:
    """Read prepared market facts and dated rules from one exact version."""

    def __init__(
        self,
        service: CanonicalDataService,
        data_version_id: str,
        *,
        day: str,
        cutoff: datetime,
    ) -> None:
        self._service = service
        self._bound = service.bind(data_version_id)
        self.day = date.fromisoformat(day)
        self._observed_at = datetime.combine(
            self.day, time(15), tzinfo=ZoneInfo("Asia/Shanghai")
        )
        inputs = self._bound.manifest.inputs
        context = inputs.context
        if (
            cutoff.utcoffset() is None
            or inputs.source_cutoff > cutoff
            or self._observed_at > cutoff
            or context.get("asset_class") != "etf"
            or not str(context.get("execution_start")) <= day <= str(context.get("end"))
        ):
            raise ValueError("Paper publication is future or lacks the execution date")
        self._publication_cutoff = max(inputs.source_cutoff, self._observed_at)
        self._cutoff = cutoff
        roster = context.get("roster")
        if not isinstance(roster, list) or not roster:
            raise ValueError("Paper publication lacks instrument identities")
        self._roster = {
            int(str(row["instrument_id"])): row
            for row in roster
            if isinstance(row, dict)
        }
        bars = service.read(
            self._bound, "etf_execution", CanonicalRead(start=self.day, end=self.day)
        )
        if "knowledge_date" not in bars.columns:
            raise ValueError("Paper execution bars lack knowledge dates")
        visible = bars.filter(
            pl.col("knowledge_date")
            <= cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date()
        )
        self._bars = {
            int(row["instrument_id"]): row for row in visible.iter_rows(named=True)
        }
        reference = service.read(self._bound, "etf_reference").filter(
            (pl.col("effective_from") <= self.day)
            & (
                pl.col("effective_to").is_null()
                | (pl.col("effective_to").cast(pl.Date) > self.day)
            )
        )
        self._reference = {
            int(identity[0]): frame.to_dicts()
            for identity, frame in reference.partition_by(
                "instrument_id", as_dict=True
            ).items()
        }
        self._calendar = service.read(self._bound, "calendar")
        self.assert_usable()

    @property
    def data_version_id(self) -> str:
        """Exact identity stored with the signal package or execution receipt."""
        return self._bound.version_id

    def assert_usable(self) -> None:
        """Recheck before publishing a package or writing a new Paper execution."""
        self._service.assert_usable(self.data_version_id)

    def prices(self) -> dict[InstrumentId, Decimal]:
        """Use the same prepared suspension valuation marks as ordinary backtests."""
        prices: dict[InstrumentId, Decimal] = {}
        for iid, row in self._bars.items():
            self._bar_publication(row)
            price = Decimal(str(row["close"]))
            if not price.is_finite() or price <= 0:
                raise ValueError("Paper valuation price is invalid")
            prices[InstrumentId(iid)] = price
        return prices

    def ticker(self, instrument_id: int) -> str:
        """Return the published business ticker for a refusal message."""
        return str(self._roster[instrument_id]["ticker"])

    def instrument_ids(self) -> tuple[int, ...]:
        """Return the fixed roster of this publication."""
        return tuple(sorted(self._roster))

    def settlement_date(self, cycle: int) -> str:
        """Require every calendar date through the selected settlement session."""
        if cycle < 0:
            raise ValueError("Paper settlement cycle must be non-negative")
        calendar = self._calendar.filter(
            pl.col("trade_date").is_between(self.day, self.day + timedelta(days=31))
        ).sort("trade_date")
        days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
        if not days or days[0] != self.day or len(days) <= cycle:
            raise ValueError("Paper publication lacks the settlement calendar")
        end = days[cycle]
        if (
            calendar.filter(pl.col("trade_date") <= end).height
            != (end - self.day).days + 1
        ):
            raise ValueError("Paper publication has a calendar gap")
        return end.isoformat()

    def rules(self, instrument_id: int) -> PaperInstrumentRulesInput:
        """Read shared dated ETF rules and explicitly retained forward fees."""
        roster = self._roster.get(instrument_id)
        day = self.day.isoformat()
        if (
            roster is None
            or str(roster.get("list_date")) > day
            or (
                roster.get("delist_date") is not None
                and str(roster["delist_date"]) <= day
            )
        ):
            raise ValueError("Paper instrument is absent or inactive")
        rows = self._reference.get(instrument_id, [])
        values = {str(row["field"]): row["value"] for row in rows if row.get("basis")}
        if len(values) != len(rows) or values.get("trading_restriction") != "none":
            raise ValueError("Paper trading restrictions are missing or ambiguous")
        fees = {
            name: _number(values.get(name), name)
            for name in (
                "commission_rate",
                "min_commission",
                "stamp_duty_rate",
                "transfer_fee_rate",
            )
        }
        listing = CashEquityListing(
            instrument_id=InstrumentId(instrument_id),
            ticker=str(roster["ticker"]),
            asset_class="etf",
            exchange=str(roster["exchange"]),
            list_date=str(roster["list_date"]),
            delist_date=str(roster["delist_date"])
            if roster.get("delist_date")
            else None,
        )
        definition, rules, _ = etf_rule_history(
            listing,
            facts=rows,
            commission_rate=fees["commission_rate"],
            start=day,
            end=day,
            trading_days=[day],
        )[0]
        return PaperInstrumentRulesInput(
            asset_class=definition.asset_class,
            exchange=definition.exchange,
            currency=definition.currency,
            tick_size=definition.tick_size,
            lot_size=definition.lot_size,
            board_segment=definition.board_segment,
            settlement_cycle=rules.settlement_cycle,
            commission_rate=fees["commission_rate"],
            min_commission=fees["min_commission"],
            stamp_duty_rate=fees["stamp_duty_rate"],
            transfer_fee_rate=fees["transfer_fee_rate"],
            price_limit_pct=rules.price_limit_pct,
            order_types_supported=rules.order_types_supported,
            max_limit_order_quantity=rules.max_limit_order_quantity,
            max_market_order_quantity=rules.max_market_order_quantity,
            min_order_quantity=rules.min_order_quantity,
        )

    def _bar_publication(self, row: dict[str, object]) -> datetime:
        known = datetime.combine(
            date.fromisoformat(str(row["knowledge_date"])),
            time(),
            tzinfo=ZoneInfo("Asia/Shanghai"),
        )
        instants = [self._publication_cutoff, known]
        for name in ("published_at", "available_at"):
            if name in row:
                value = datetime.fromisoformat(str(row[name]).replace("Z", "+00:00"))
                if value.utcoffset() is None:
                    raise ValueError(f"Paper {name} must be timezone-aware")
                instants.append(value)
        latest = max(instants)
        if latest > self._cutoff:
            raise ValueError("Paper bar is not visible at the cutoff")
        return latest

    def market(self, instrument_id: int) -> PaperMarketSnapshotInput:
        """Read a fully normalized bar; never derive prices or rescale units per run."""
        row = self._bars.get(instrument_id)
        if row is None or instrument_id not in self._roster:
            raise ValueError("Paper publication lacks the requested instrument bar")
        return PaperMarketSnapshotInput(
            dataset_id="etf_daily",
            source=str(self._bound.manifest.inputs.context["source"]),
            source_snapshot_id=f"canonical:{self.data_version_id}",
            observed_at=self._observed_at,
            publication_cutoff=self._bar_publication(row),
            open=_number(row.get("open"), "open"),
            high=_number(row.get("high"), "high"),
            low=_number(row.get("low"), "low"),
            close=_number(row.get("close"), "close"),
            prev_close=_number(row.get("pre_close"), "pre_close"),
            volume=_number(row.get("volume"), "volume"),
            amount=_number(row.get("amount"), "amount"),
            is_suspended=bool(row["is_suspended"]),
            limit_up=_number(row.get("limit_up"), "limit_up"),
            limit_down=_number(row.get("limit_down"), "limit_down"),
        )


def _number(value: object, name: str) -> float:
    try:
        number = float(str(value))
    except ValueError as error:
        raise ValueError(f"Paper {name} is missing or invalid") from error
    if not isfinite(number) or number < 0:
        raise ValueError(f"Paper {name} is invalid")
    return number
