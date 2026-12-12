"""Tests for MetadataService.resolve_source_ticker method."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from ditto_data.errors import IdentifierNotFoundError
from ditto_data.services.metadata_service import MetadataService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_kernel import AmbiguousTickerError


@pytest.fixture
def control_store(tmp_path: Path) -> StateControlStore:
    """Create a real tmp StateControlStore seeded with test instruments."""
    store = StateControlStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(1991, 4, 3),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                ts_code="600519.SH",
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
def service(control_store: StateControlStore) -> MetadataService:
    """Build MetadataService backed by real StateControlStore."""
    return MetadataService(control_store=control_store)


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
        control_store: StateControlStore,
        service: MetadataService,
    ) -> None:
        """歧义 ticker 应抛出 AmbiguousTickerError."""
        control_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=1_000_099,
                    ts_code="000001.SH",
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
