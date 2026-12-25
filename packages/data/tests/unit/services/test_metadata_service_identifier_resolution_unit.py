"""Tests for MetadataService.instrument.resolve_instrument_identifier unified entry."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel import AmbiguousTickerError, NoIdentifierProvidedError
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
def catalog_store(tmp_path: Path) -> LakeCatalogStore:
    """Create a real tmp LakeCatalogStore."""
    return LakeCatalogStore(tmp_path / "state")


@pytest.fixture
def service(
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
) -> MetadataService:
    """Build MetadataService backed by real ReferenceStore and LakeCatalogStore."""
    return MetadataService(
        reference_store=reference_store,
        catalog_store=catalog_store,
    )


@pytest.mark.unit
class TestResolveInstrumentIdentifier:
    """测试 resolve_instrument_identifier 统一入口."""

    def test_instrument_id_queries_existence(self, service: MetadataService) -> None:
        """传入 instrument_id 时应查询 ReferenceStore，存在则返回 int."""
        result = service.instrument.resolve_instrument_identifier(
            instrument_id=1_000_001,
            source="tushare",
        )

        assert isinstance(result, int)
        assert result == 1_000_001

    def test_instrument_id_not_found_returns_none(
        self, service: MetadataService
    ) -> None:
        """传入不存在的 instrument_id 时应返回 None，不抛异常."""
        result = service.instrument.resolve_instrument_identifier(
            instrument_id=9_999_999,
            source="tushare",
        )

        assert result is None

    def test_standard_ticker_to_instrument_id(self, service: MetadataService) -> None:
        """standard_ticker 应转换为 Tushare 代码并解析为 instrument_id."""
        result = service.instrument.resolve_instrument_identifier(
            standard_ticker="000001.XSHE",
            source="tushare",
        )

        assert isinstance(result, int)
        assert result == 1_000_001

    def test_ticker_to_instrument_id(self, service: MetadataService) -> None:
        """唯一裸 ticker 应解析为 instrument_id."""
        result = service.instrument.resolve_instrument_identifier(
            ticker="600519",
            source="tushare",
            asset_class="stock",
        )

        assert isinstance(result, int)
        assert result == 1_000_002

    def test_priority_instrument_id_over_ticker(self, service: MetadataService) -> None:
        """同时传入 instrument_id 和 ticker 时，instrument_id 优先."""
        result = service.instrument.resolve_instrument_identifier(
            instrument_id=1_000_001,
            ticker="600519",
            source="tushare",
        )

        assert isinstance(result, int)
        assert result == 1_000_001

    def test_no_identifier_raises_no_identifier_provided_error(
        self, service: MetadataService
    ) -> None:
        """未提供任何标识符时应抛出 NoIdentifierProvidedError."""
        with pytest.raises(NoIdentifierProvidedError):
            service.instrument.resolve_instrument_identifier(
                source="tushare",
            )

    def test_ticker_not_found_returns_none(self, service: MetadataService) -> None:
        """ticker 找不到对应标的时应返回 None，不抛异常."""
        result = service.instrument.resolve_instrument_identifier(
            ticker="999999",
            source="tushare",
            asset_class="stock",
        )

        assert result is None

    def test_standard_ticker_not_found_returns_none(
        self, service: MetadataService
    ) -> None:
        """standard_ticker 找不到对应标的时应返回 None，不抛异常."""
        result = service.instrument.resolve_instrument_identifier(
            standard_ticker="999999.XSHE",
            source="tushare",
        )

        assert result is None

    def test_asof_passed_to_resolve_instrument_id(
        self,
        reference_store: ReferenceStore,
        service: MetadataService,
    ) -> None:
        """asof 参数应按半开区间在 ReferenceStore.instrument_alias 上解析."""
        reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=1_000_003,
                    vendor_code="000001_NEW.SZ",
                    ticker="000001_NEW",
                    name="更名标的",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(2025, 1, 1),
                    is_active=True,
                )
            ]
        )
        reference_store.upsert_alias(
            instrument_id=1_000_001,
            source="tushare",
            alias_code="000001.SZ",
            effective_from=date(2020, 1, 1),
            effective_to=date(2025, 1, 1),
        )
        reference_store.upsert_alias(
            instrument_id=1_000_003,
            source="tushare",
            alias_code="000001.SZ",
            effective_from=date(2025, 1, 1),
            effective_to=None,
        )

        early = service.instrument.resolve_instrument_identifier(
            standard_ticker="000001.XSHE",
            source="tushare",
            asof="2024-01-01",
        )
        later = service.instrument.resolve_instrument_identifier(
            standard_ticker="000001.XSHE",
            source="tushare",
            asof="2025-06-01",
        )

        assert early == 1_000_001
        assert later == 1_000_003

    def test_ambiguous_ticker_raises_error(
        self,
        reference_store: ReferenceStore,
        service: MetadataService,
    ) -> None:
        """多只标的共享同一裸 ticker 时应抛出 AmbiguousTickerError."""
        reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=3_000_001,
                    vendor_code="000001.SH",
                    ticker="000001",
                    name="上证指数",
                    asset_class="index",
                    exchange="SSE",
                    list_date=date(1990, 12, 19),
                    is_active=True,
                )
            ]
        )

        with pytest.raises(AmbiguousTickerError):
            service.instrument.resolve_instrument_identifier(
                ticker="000001",
                source="tushare",
            )

    def test_positional_shorthand_resolves_id_ts_code_and_ticker(
        self, service: MetadataService
    ) -> None:
        """单参数位置调用继续兼容 int ID / ts_code / standard_ticker / 裸 ticker."""
        assert service.instrument.resolve_instrument_identifier(1_000_001) == 1_000_001
        assert (
            service.instrument.resolve_instrument_identifier("600519.SH") == 1_000_002
        )
        assert (
            service.instrument.resolve_instrument_identifier("000001.XSHE") == 1_000_001
        )
        assert service.instrument.resolve_instrument_identifier("600519") == 1_000_002
        assert service.instrument.resolve_instrument_identifier(9_999_999) is None

    def test_out_of_int64_range_returns_none_or_empty(
        self,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        service: MetadataService,
    ) -> None:
        """Out-of-range int64 bounds fail closed without SQLite OverflowError."""
        huge = 1 << 80
        assert reference_store.get_instrument(huge) is None
        assert reference_store.get_instrument(-huge) is None
        assert reference_store.list_instruments(limit=10, offset=huge) == []
        assert reference_store.list_instruments(limit=10, offset=-huge) == []
        assert reference_store.list_instruments(limit=huge, offset=0) == []
        assert reference_store.list_instruments(limit=-huge, offset=0) == []
        # When limit is None, offset is ignored consistently even for huge offsets.
        all_rows = reference_store.list_instruments(limit=None, offset=10)
        assert reference_store.list_instruments(limit=None, offset=huge) == all_rows
        assert catalog_store.list_instrument_dq_anomalies(huge) == []
        assert catalog_store.list_instrument_dq_anomalies(-huge) == []
        assert catalog_store.list_instrument_dq_anomalies(1_000_001, limit=huge) == []
        assert service.instrument.resolve_instrument_identifier(huge) is None
