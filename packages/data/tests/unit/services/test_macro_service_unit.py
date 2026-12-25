"""Unit tests for MacroService backed by LakePartitionWriter + LakeQueryService."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.macro_service import MacroService
from ditto_kernel.query_clock import QueryClock


def _seed_calendar(store: ReferenceStore) -> None:
    days: list[tuple[date, bool]] = []
    for month, num_days in ((5, 31), (6, 30), (7, 31)):
        for day_num in range(1, num_days + 1):
            d = date(2026, month, day_num)
            days.append((d, d.weekday() < 5))
    store.upsert_trading_calendar("SSE", days)


def _build_env(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakePartitionWriter, MacroService]:
    state_root = tmp_path / "state"
    reference_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_calendar(reference_store)
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    lake_query = LakeQueryService(cache=cache, reference_store=reference_store)
    service = MacroService(lake_query=lake_query, catalog_store=catalog_store)
    return reference_store, writer, service


def _seed_macro_partitions(
    writer: LakePartitionWriter, reference_store: ReferenceStore
) -> None:
    from ditto_kernel.reference import InstrumentMasterRow

    reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=8_000_001,
                vendor_code="CN_BOND_YIELD_10Y",
                ticker="CN_BOND_YIELD_10Y",
                name="CN 10Y Treasury Yield",
                asset_class="rate",
                exchange="CFETS",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=8_000_002,
                vendor_code="US_BOND_YIELD_10Y",
                ticker="US_BOND_YIELD_10Y",
                name="US 10Y Treasury Yield",
                asset_class="rate",
                exchange="FRED",
                is_active=True,
            ),
        ]
    )
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [8_000_001],
                "trade_date": [date(2026, 6, 5)],
                "yield_rate": [0.0215],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "rate_us_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [8_000_002],
                "trade_date": [date(2026, 6, 5)],
                "available_date": [date(2026, 6, 8)],
                "yield_rate": [0.0425],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["CN_CPI", "CN_GDP"],
                "obs_date": [date(2026, 5, 31), date(2026, 6, 30)],
                "period_end_date": [date(2026, 5, 31), date(2026, 6, 30)],
                "available_date": [date(2026, 6, 12), date(2026, 7, 20)],
                "value": [0.004, 0.051],
                "frequency": ["monthly", "quarterly"],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_CPI_INDEX", "US_CPI_INDEX"],
                "series_id": ["CPIAUCSL", "CPIAUCSL"],
                "obs_date": [date(2026, 5, 1), date(2026, 5, 1)],
                "realtime_start": [date(2026, 6, 5), date(2026, 6, 8)],
                "realtime_end": [date(2026, 6, 7), date(2026, 6, 8)],
                "available_date": [date(2026, 6, 8), date(2026, 6, 9)],
                "value": [315.1, 315.9],
                "is_pit_revised": [True, True],
                "frequency": ["monthly", "monthly"],
                "unit": ["index", "index"],
            }
        ),
        partition_key="all",
    )


@pytest.mark.unit
class TestMacroServiceFindIndicators:
    def test_combines_cn_and_us_series_with_strict_pit_visibility(
        self, tmp_path: Path
    ) -> None:
        ref_store, writer, service = _build_env(tmp_path)
        _seed_macro_partitions(writer, ref_store)

        # Friday 2026-06-05 POST_CLOSE: only CN 10Y bond visible;
        # US Fri close arrives Monday PRE_OPEN; CN CPI arrives Jun 12.
        fri_df = service.find_indicators(clock=QueryClock.post_close(date(2026, 6, 5)))
        assert fri_df.columns == ["code", "date", "value", "region"]
        assert fri_df.to_dicts() == [
            {
                "code": "CN_BOND_YIELD_10Y",
                "date": date(2026, 6, 5),
                "value": pytest.approx(0.0215),
                "region": "cn",
            }
        ]

        # Monday 2026-06-08 PRE_OPEN: US Fri series (initial CPI=315.1) visible;
        # Monday ALFRED revision (315.9) not yet visible until Tue PRE_OPEN.
        mon_df = service.find_indicators(clock=QueryClock.pre_open(date(2026, 6, 8)))
        mon_values = {r["code"]: (r["value"], r["region"]) for r in mon_df.to_dicts()}
        assert mon_values == {
            "CN_BOND_YIELD_10Y": (pytest.approx(0.0215), "cn"),
            "US_BOND_YIELD_10Y": (pytest.approx(0.0425), "us"),
            "US_CPI_INDEX": (pytest.approx(315.1), "us"),
        }

        # Tuesday 2026-06-09 PRE_OPEN: revised US CPI (315.9) replaces 315.1.
        tue_df = service.find_indicators(clock=QueryClock.pre_open(date(2026, 6, 9)))
        cpi_rows = tue_df.filter(pl.col("code") == "US_CPI_INDEX")
        assert cpi_rows.height == 1
        assert cpi_rows["value"].item() == pytest.approx(315.9)

        # June 12 POST_CLOSE: CN CPI visible, CN GDP (Jul 20) still hidden.
        jun12_df = service.find_indicators(
            clock=QueryClock.post_close(date(2026, 6, 12))
        )
        codes_jun12 = set(jun12_df["code"].to_list())
        assert "CN_CPI" in codes_jun12
        assert "CN_GDP" not in codes_jun12

    def test_filters_by_codes_and_date_range(self, tmp_path: Path) -> None:
        ref_store, writer, service = _build_env(tmp_path)
        _seed_macro_partitions(writer, ref_store)

        filtered = service.find_indicators(
            codes=["CN_CPI", "US_CPI_INDEX", "UNKNOWN_CODE"],
            start=date(2026, 5, 1),
            end=date(2026, 5, 31),
            clock=QueryClock.post_close(date(2026, 6, 15)),
        )
        assert filtered["code"].to_list() == ["CN_CPI", "US_CPI_INDEX"]
        assert filtered["region"].to_list() == ["cn", "us"]

        empty = service.find_indicators(
            codes=["NON_EXISTENT"],
            clock=QueryClock.post_close(date(2026, 6, 15)),
        )
        assert empty.is_empty()
        assert empty.columns == ["code", "date", "value", "region"]

    def test_resolves_clock_from_asof_or_watermark_and_fails_closed_when_empty(
        self, tmp_path: Path
    ) -> None:
        ref_store, writer, service = _build_env(tmp_path)

        # Empty lake + no watermark + no clock -> fail closed
        with pytest.raises(ValueError, match="QueryClock"):
            service.find_indicators()

        # Explicit clock on empty lake returns typed empty DataFrame
        empty_df = service.find_indicators(asof="2026-06-10")
        assert empty_df.is_empty()
        assert empty_df.schema == {
            "code": pl.String,
            "date": pl.Date,
            "value": pl.Float64,
            "region": pl.String,
        }

        # Once partitions are committed, watermark resolves default clock automatically
        _seed_macro_partitions(writer, ref_store)
        auto_df = service.find_indicators()
        assert not auto_df.is_empty()
        assert "CN_BOND_YIELD_10Y" in auto_df["code"].to_list()


@pytest.mark.unit
class TestMacroServiceCatalog:
    def test_list_indicators_returns_cn_and_us_catalog_with_category_filter(
        self, tmp_path: Path
    ) -> None:
        _, _, service = _build_env(tmp_path)

        catalog = service.list_indicators()
        assert not catalog.is_empty()
        assert set(catalog.columns) == {
            "code",
            "name",
            "category",
            "frequency",
            "need_pit",
            "source",
        }
        codes = set(catalog["code"].to_list())
        assert "CN_BOND_YIELD_10Y" in codes
        assert "CN_CPI" in codes
        assert "US_CPI_INDEX" in codes
        assert "US_GDP_QOQ" in codes

        rates = service.list_indicators(category="rates")
        assert not rates.is_empty()
        assert set(rates["category"].to_list()) == {"rates"}
        assert "CN_BOND_YIELD_10Y" in rates["code"].to_list()

        service.close()
