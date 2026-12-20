"""Lake v2 ETF market & rule inputs for forward Paper valuation and execution."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_types import AdjType
from ditto_features.panel.etf_price_limits import etf_limit_pct, etf_price_limits
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow

from ditto_application.contracts.paper import (
    PaperInstrumentRulesInput,
    PaperMarketSnapshotInput,
)
from ditto_application.exceptions import AppProcessError

__all__ = ["PublishedPaperInputs"]

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_DEFAULT_ETF_COMMISSION_RATE = 0.0001
_DEFAULT_ETF_TICK_SIZE = 0.001
_DEFAULT_ETF_LOT_SIZE = 100
_DEFAULT_ETF_SETTLEMENT_CYCLE = 1
_LAKE_VERSION_PARTS = 3
_EXCHANGE_MIC_MAP: dict[str, str] = {
    "SSE": "XSHG",
    "SZSE": "XSHE",
    "XSHG": "XSHG",
    "XSHE": "XSHE",
}


class PublishedPaperInputs:
    """Read PIT-visible ETF market facts and derived rules from Lake v2."""

    def __init__(
        self,
        lake_market: LakeMarketReader,
        data_version_id: str | None = None,
        *,
        day: str,
        cutoff: datetime | None = None,
        clock: QueryClock | None = None,
    ) -> None:
        self._lake_market = lake_market
        self.day = date.fromisoformat(day)
        self._observed_at = datetime.combine(self.day, time(15), tzinfo=_SHANGHAI)

        if clock is not None:
            self._clock = clock
            self._cutoff = (
                cutoff
                if cutoff is not None
                else datetime.combine(
                    clock.as_of_date,
                    time(20, 30) if clock.phase == "POST_CLOSE" else time(9, 0),
                    tzinfo=_SHANGHAI,
                )
            )
        elif cutoff is not None:
            if cutoff.utcoffset() is None:
                raise AppProcessError("Paper cutoff timestamp must be timezone-aware")
            self._cutoff = cutoff
            self._clock = clock_from_cutoff(cutoff)
        else:
            raise AppProcessError(
                "Paper inputs require an explicit QueryClock or cutoff"
            )

        if self._clock.as_of_date < self.day or (
            self._clock.as_of_date == self.day and self._clock.phase != "POST_CLOSE"
        ):
            raise AppProcessError(
                "Paper execution date is not yet visible at the requested QueryClock"
            )

        self._version_id = data_version_id or lake_market.version_id(
            "etf_bars_nav_daily"
        )
        etfs = lake_market.reference_store.list_instruments(asset_class="etf")
        if not etfs:
            raise AppProcessError("Control store lacks ETF instrument identities")
        self._roster: dict[int, InstrumentMasterRow] = {
            row.instrument_id: row for row in etfs
        }

        bars = lake_market.bars(
            asset_class="etf",
            clock=self._clock,
            start=self.day,
            end=self.day,
            adj=AdjType.NONE,
        )
        self._bars: dict[int, dict[str, object]] = {
            int(row["instrument_id"]): row for row in bars.iter_rows(named=True)
        }
        self._calendar = lake_market.calendar(self.day, self.day + timedelta(days=31))

    @property
    def data_version_id(self) -> str:
        """Lake v2 generation token stored with signal package or execution receipt."""
        return self._version_id

    @property
    def clock(self) -> QueryClock:
        """Bound QueryClock for this Paper session read."""
        return self._clock

    def assert_usable(self) -> None:
        """Verify pinned Lake v2 dataset is usable and not drifted before writing."""
        wm = self._lake_market.catalog_store.get_watermark("etf_bars_nav_daily")
        if wm is not None and wm.status == "failed":
            raise AppProcessError(
                "Paper input dataset etf_bars_nav_daily is failed or revoked"
            )
        if self._version_id.startswith("lake-v2:"):
            parts = self._version_id.split(":")
            if len(parts) != _LAKE_VERSION_PARTS or not parts[2].startswith("gen-"):
                raise AppProcessError(
                    f"Malformed Lake v2 data_version_id: {self._version_id!r}"
                )
            ds_key = parts[1]
            try:
                pinned_gen = int(parts[2].removeprefix("gen-"))
            except ValueError as exc:
                raise AppProcessError(
                    f"Malformed Lake v2 data_version_id: {self._version_id!r}"
                ) from exc
            pinned_wm = self._lake_market.catalog_store.get_watermark(ds_key)
            if pinned_wm is None:
                msg = (
                    f"Lake v2 dataset {ds_key!r} has no watermark for "
                    + f"{self._version_id!r}"
                )
                raise AppProcessError(msg)
            if pinned_wm.status == "failed":
                raise AppProcessError(
                    f"Lake v2 dataset {ds_key!r} is failed or revoked"
                )
            if pinned_wm.lake_generation_id != pinned_gen:
                msg = (
                    f"Lake v2 dataset {ds_key!r} generation drifted "
                    + f"(pinned={pinned_gen}, current={pinned_wm.lake_generation_id})"
                )
                raise AppProcessError(msg)

    def prices(self) -> dict[InstrumentId, Decimal]:
        """Return PIT-visible ETF close prices for valuation."""
        prices: dict[InstrumentId, Decimal] = {}
        for iid, row in self._bars.items():
            price = Decimal(str(row["close"]))
            if not price.is_finite() or price <= 0:
                raise AppProcessError("Paper valuation price is invalid")
            prices[InstrumentId(iid)] = price
        return prices

    def ticker(self, instrument_id: int) -> str:
        """Return canonical business ticker for an ETF."""
        return self._roster[instrument_id].ticker

    def instrument_ids(self) -> tuple[int, ...]:
        """Return sorted ETF instrument IDs in the control store."""
        return tuple(sorted(self._roster))

    def settlement_date(self, cycle: int) -> str:
        """Resolve T+cycle open trading session from Tier 2 trading calendar."""
        if cycle < 0:
            raise AppProcessError("Paper settlement cycle must be non-negative")
        calendar = self._calendar.filter(
            pl.col("trade_date").is_between(self.day, self.day + timedelta(days=31))
        ).sort("trade_date")
        days = calendar.filter(pl.col("is_open") == 1)["trade_date"].to_list()
        if not days or days[0] != self.day or len(days) <= cycle:
            raise AppProcessError("Control store lacks the settlement calendar")
        end = days[cycle]
        if (
            calendar.filter(pl.col("trade_date") <= end).height
            != (end - self.day).days + 1
        ):
            raise AppProcessError("Control store trading calendar has a gap")
        return end.isoformat()

    def rules(self, instrument_id: int) -> PaperInstrumentRulesInput:
        """Build ETF execution rules from ``instrument_master`` (Data Layer v2)."""
        master = self._roster.get(instrument_id)
        if (
            master is None
            or (master.list_date is not None and master.list_date > self.day)
            or (master.delist_date is not None and master.delist_date <= self.day)
        ):
            raise AppProcessError("Paper instrument is absent or inactive")

        exchange_mic = _EXCHANGE_MIC_MAP.get(master.exchange.upper())
        if exchange_mic is None:
            raise AppProcessError(f"Unsupported ETF exchange: {master.exchange}")

        settlement_cycle = (
            master.settlement_cycle
            if master.settlement_cycle is not None
            else _DEFAULT_ETF_SETTLEMENT_CYCLE
        )
        limit_pct = etf_limit_pct(None, master.price_limit_rate)
        closing_auction = exchange_mic == "XSHE" or self.day.isoformat() >= "2026-07-06"
        category = master.etf_category or "broad_equity"
        return PaperInstrumentRulesInput(
            asset_class="etf",
            exchange=exchange_mic,
            currency="CNY",
            tick_size=_DEFAULT_ETF_TICK_SIZE,
            lot_size=_DEFAULT_ETF_LOT_SIZE,
            board_segment=f"{category}_etf",
            settlement_cycle=settlement_cycle,
            commission_rate=_DEFAULT_ETF_COMMISSION_RATE,
            min_commission=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            price_limit_pct=limit_pct,
            order_types_supported=(
                ("market", "limit", "market_on_close")
                if closing_auction
                else ("market", "limit")
            ),
            max_limit_order_quantity=1_000_000,
            max_market_order_quantity=1_000_000,
            min_order_quantity=_DEFAULT_ETF_LOT_SIZE,
        )

    def market(self, instrument_id: int) -> PaperMarketSnapshotInput:
        """Read one PIT-visible ETF bar with derived price limits."""
        row = self._bars.get(instrument_id)
        master = self._roster.get(instrument_id)
        if row is None or master is None:
            raise AppProcessError("Lake v2 lacks the requested ETF bar")

        pre_close = _number(row.get("pre_close"), "pre_close")
        raw_up = row.get("up_limit")
        raw_down = row.get("down_limit")
        if (
            isinstance(raw_up, (int, float))
            and not isinstance(raw_up, bool)
            and isfinite(float(raw_up))
            and float(raw_up) > 0.0
            and isinstance(raw_down, (int, float))
            and not isinstance(raw_down, bool)
            and isfinite(float(raw_down))
            and float(raw_down) > 0.0
        ):
            limit_up, limit_down = float(raw_up), float(raw_down)
        else:
            limit_up, limit_down = etf_price_limits(
                pre_close, row.get("price_limit_rate"), master.price_limit_rate
            )
        volume = _number(row.get("volume"), "volume")
        source = str(row.get("source") or "tushare")
        return PaperMarketSnapshotInput(
            dataset_id="etf_bars_nav_daily",
            source=source,
            source_snapshot_id=self._version_id,
            observed_at=self._observed_at,
            publication_cutoff=self._observed_at,
            open=_number(row.get("open"), "open"),
            high=_number(row.get("high"), "high"),
            low=_number(row.get("low"), "low"),
            close=_number(row.get("close"), "close"),
            prev_close=pre_close,
            volume=volume,
            amount=_number(row.get("amount"), "amount"),
            is_suspended=bool(row.get("is_suspended", False)),
            limit_up=limit_up,
            limit_down=limit_down,
        )


def _number(value: object, name: str) -> float:
    if value is None or isinstance(value, bool):
        raise AppProcessError(f"Paper {name} is missing or invalid")
    try:
        number = float(str(value))
    except ValueError as error:
        raise AppProcessError(f"Paper {name} is missing or invalid") from error
    if not isfinite(number) or number < 0:
        raise AppProcessError(f"Paper {name} is invalid")
    return number
