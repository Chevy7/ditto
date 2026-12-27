"""Tests for MetadataService.resolve_source_ticker method."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors import IdentifierNotFoundError
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel import AmbiguousTickerError
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


@pytest.fixture
def reference_store(tmp_path: Path) -> ReferenceStore:
    """Create a real tmp ReferenceStore seeded with test instruments."""
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(1991, 4, 3),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                list_date=date(2001, 8, 27),
                is_active=True,
            ),
        ]
    )
    return store


@pytest.fixture
def service(reference_store: ReferenceStore) -> MetadataService:
    """Build MetadataService backed by real ReferenceStore."""
    return MetadataService(reference_store=reference_store)


@pytest.mark.unit
class TestResolveSourceTicker:
    """测试 resolve_source_ticker 方法."""

    def test_resolve_by_instrument_id(self, service: MetadataService) -> None:
        """instrument_id 优先级最高，覆盖 standard_ticker 与 ticker."""
        result = service.resolve_source_ticker(
            ticker="600519",
            standard_ticker="600519.XSHG",
            instrument_id=1_000_001,
            asset_class="stock",
            source="tushare",
        )

        assert result == "000001.SZ"

    def test_resolve_by_standard_ticker(self, service: MetadataService) -> None:
        """standard_ticker 应转换为 canonical source_ticker."""
        result = service.resolve_source_ticker(
            standard_ticker="000001.XSHE",
            asset_class="stock",
            source="tushare",
        )

        assert result == "000001.SZ"

    def test_resolve_by_ticker_unique(self, service: MetadataService) -> None:
        """唯一 ticker 应正常解析."""
        result = service.resolve_source_ticker(
            ticker="600519",
            asset_class="stock",
            source="tushare",
        )

        assert result == "600519.SH"

    def test_resolve_by_ticker_ambiguous_raises_error(
        self,
        reference_store: ReferenceStore,
        service: MetadataService,
    ) -> None:
        """歧义 ticker 应抛出 AmbiguousTickerError."""
        reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=1_000_099,
                    vendor_code="000001.SH",
                    ticker="000001",
                    name="同码冲突标的",
                    asset_class="stock",
                    exchange="SSE",
                    list_date=date(1995, 1, 1),
                    is_active=True,
                )
            ]
        )

        with pytest.raises(AmbiguousTickerError) as exc_info:
            service.resolve_source_ticker(
                ticker="000001",
                asset_class="stock",
                source="tushare",
            )

        assert "歧义" in str(exc_info.value) or "Ambiguous" in str(exc_info.value)

    def test_no_identifier_raises_error(self, service: MetadataService) -> None:
        """未提供任何标识符应抛出 ValueError."""
        with pytest.raises(ValueError, match="必须指定"):
            service.resolve_source_ticker(
                asset_class="stock",
                source="tushare",
            )

    def test_not_found_ticker_raises_error(self, service: MetadataService) -> None:
        """未找到 ticker 应抛出 IdentifierNotFoundError."""
        with pytest.raises(IdentifierNotFoundError) as exc_info:
            service.resolve_source_ticker(
                ticker="999999",
                asset_class="stock",
                source="tushare",
            )

        err_msg = str(exc_info.value).lower()
        assert "未找到" in str(exc_info.value) or "not found" in err_msg

    def test_not_found_instrument_id_raises_error(
        self, service: MetadataService
    ) -> None:
        """未找到 instrument_id 应抛出 IdentifierNotFoundError."""
        with pytest.raises(IdentifierNotFoundError) as exc_info:
            service.resolve_source_ticker(
                instrument_id=9_999_999,
                asset_class="stock",
                source="tushare",
            )

        err_msg = str(exc_info.value).lower()
        assert "未找到" in str(exc_info.value) or "not found" in err_msg


@pytest.mark.unit
def test_find_industries_reads_canonical_ref_industry_member_columns(
    tmp_path: Path,
) -> None:
    """Correctness #24: find_industries selects industry_code and industry_name."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=catalog_store),
        reference_store=ref_store,
    )
    from ditto_kernel.reference import TaxonomySectorRow

    ref_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code="801780.SI",
                level=1,
                sector_name="银行",
                parent_code=None,
            ),
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code="801120.SI",
                level=1,
                sector_name="食品饮料",
                parent_code=None,
            ),
        ]
    )
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"] * 3,
                "instrument_id": [1, 2, 3],
                "l1_code": ["801780.SI", "801780.SI", "801120.SI"],
                "l2_code": [None, None, None],
                "l3_code": [None, None, None],
                "effective_from": [date(2020, 1, 1)] * 3,
                "effective_to": [date(9999, 12, 31)] * 3,
                "raw_effective_from": [date(2020, 1, 1)] * 3,
                "available_date": [date(2020, 1, 1)] * 3,
            },
            schema_overrides={"l2_code": pl.String, "l3_code": pl.String},
        ),
        partition_key="all",
    )
    svc = MetadataService(
        reference_store=ref_store,
        catalog_store=catalog_store,
        lake_query=query_svc,
    )
    industries = svc.instrument.find_industries(
        clock=QueryClock.post_close(date(2026, 6, 1))
    )
    assert industries.columns == ["industry_id", "industry_name"]
    assert industries.to_dicts() == [
        {"industry_id": "801120.SI", "industry_name": "食品饮料"},
        {"industry_id": "801780.SI", "industry_name": "银行"},
    ]


@pytest.mark.unit
def test_find_securities_handles_sparse_nullable_columns_beyond_100_rows(
    tmp_path: Path,
) -> None:
    """Regression: >100 rows with delist_date=None before row 105 must not crash."""
    store = ReferenceStore(tmp_path / "state")
    rows: list[InstrumentMasterRow] = []
    for idx in range(1, 111):
        is_delisted = idx == 105
        is_etf = idx == 106
        rows.append(
            InstrumentMasterRow(
                instrument_id=1_000_000 + idx,
                vendor_code=f"{idx:06d}.{'SH' if is_etf else 'SZ'}",
                ticker=f"{idx:06d}",
                name=f"标的{idx}",
                asset_class="etf" if is_etf else "stock",
                exchange="SSE" if is_etf else "SZSE",
                board=None if idx <= 104 else "MAIN",
                list_date=date(2020, 1, 2),
                delist_date=date(2026, 6, 30) if is_delisted else None,
                is_active=not is_delisted,
                etf_category="broad_index" if is_etf else None,
                settlement_cycle=1 if is_etf else None,
                price_limit_rate=0.10 if is_etf else None,
                nav_lag_days=0 if is_etf else None,
            )
        )
    store.upsert_instruments(rows)
    svc = MetadataService(reference_store=store)

    all_sec = svc.find_securities()
    assert all_sec.height == 110
    page = svc.find_securities(instrument_ids=[1_000_105, 1_000_106, 1_000_106, 999])
    assert sorted(page["instrument_id"].to_list()) == [1_000_105, 1_000_106]
    assert svc.find_securities(instrument_ids=[], is_active=True).is_empty()
    assert svc.find_securities(
        instrument_ids=[1_000_105], source_tickers=["000106.SH"]
    ).is_empty()
    assert svc.find_securities(instrument_ids=[1_000_105, 1_000_106], is_active=True)[
        "instrument_id"
    ].to_list() == [1_000_106]
    delisted = all_sec.filter(pl.col("instrument_id") == 1_000_105).to_dicts()[0]
    assert delisted["delist_date"] == "2026-06-30"
    etf_df = svc.instrument.find_etf_reference()
    assert etf_df.height == 1
    assert etf_df.to_dicts()[0]["etf_category"] == "broad_index"
