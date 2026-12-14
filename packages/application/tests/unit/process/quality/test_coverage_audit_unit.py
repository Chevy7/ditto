"""PriceCoverageAuditService 编排单测（Data Layer v2 / Lake v2）.

stub MarketService/MetadataService/CapitalStore 注入合成 Lake v2 帧，验证：
- 名册取 is_active=None 全量（退市保留，幸存者偏差防护）；
- 股票路径从 equity_daily 提取 active bars、is_suspended 状态与 adj_factor；
- ETF 路径无状态数据集（no_status_dataset 证据边界）+ adj_factor 缺失检查；
- 资金面 moneyflow / fund_share 档位与报告 to_dict 形状。
"""

from datetime import date
from typing import Any

import polars as pl
import pytest
from ditto_application.exceptions import AppError
from ditto_application.processes.quality.coverage_audit import (
    PriceCoverageAuditRequest,
    PriceCoverageAuditService,
)
from ditto_kernel.query_clock import QueryClock

MON, TUE, WED, THU, FRI = (
    date(2024, 1, 1),
    date(2024, 1, 2),
    date(2024, 1, 3),
    date(2024, 1, 4),
    date(2024, 1, 5),
)


class _MarketStub:
    def __init__(self, *, asset_class: str = "stock") -> None:
        self.asset_class = asset_class
        self.calls: list[str] = []

    def _stock_frame(self) -> pl.DataFrame:
        # 证券 1 活跃（WED 停牌）；证券 2 于 TUE 退市（生命周期仅 MON/TUE）。
        rows = [
            (1, MON, False, 1.0),
            (1, TUE, False, 1.0),
            (1, WED, True, 1.0),
            (1, THU, False, 1.0),
            (1, FRI, False, 1.0),
            (2, MON, False, 1.0),
            (2, TUE, False, 1.0),
        ]
        return pl.DataFrame(
            {
                "instrument_id": [r[0] for r in rows],
                "trade_date": [r[1] for r in rows],
                "is_suspended": [r[2] for r in rows],
                "adj_factor": [r[3] for r in rows],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "is_suspended": pl.Boolean,
                "adj_factor": pl.Float64,
            },
        )

    def _etf_frame(self) -> pl.DataFrame:
        # 证券 1 缺 WED；证券 2 缺 TUE 的 adj_factor → adj_factor_missing = 1。
        rows: list[tuple[int, date, float | None]] = [
            (1, MON, 1.0),
            (1, TUE, 1.0),
            (1, THU, 1.0),
            (1, FRI, 1.0),
            (2, MON, 1.0),
            (2, TUE, None),
        ]
        return pl.DataFrame(
            {
                "instrument_id": [r[0] for r in rows],
                "trade_date": [r[1] for r in rows],
                "adj_factor": [r[2] for r in rows],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "adj_factor": pl.Float64,
            },
        )

    def get_stock_bars(
        self,
        *,
        clock: QueryClock | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> pl.DataFrame:
        _ = clock
        self.calls.append(f"stock_bars:{start}:{end}")
        return self._stock_frame()

    def get_etf_bars(
        self,
        *,
        clock: QueryClock | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> pl.DataFrame:
        _ = clock
        self.calls.append(f"etf_bars:{start}:{end}")
        return self._etf_frame()

    def get_fund_share(
        self,
        *,
        clock: QueryClock | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> pl.DataFrame:
        _ = clock
        self.calls.append(f"fund_share:{start}:{end}")
        return pl.DataFrame(
            {
                "instrument_id": [1, 2, 2],
                "trade_date": [MON, MON, TUE],
            },
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
        )


class _InstrumentStub:
    """名册桩：find_securities 以 kwargs 形态挂在 MetadataService 门面层."""

    def __init__(self, asset_class: str) -> None:
        self.asset_class = asset_class
        self.seen_kwargs: dict[str, Any] = {}

    def find_securities(self, **kwargs: Any) -> pl.DataFrame:
        self.seen_kwargs = kwargs
        return pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "source_ticker": ["000001.SZ", "000002.SZ"],
                "list_date": ["2023-06-01", "2023-06-01"],
                "delist_date": [None, "2024-01-02"],
            },
            schema={
                "instrument_id": pl.Int64,
                "source_ticker": pl.String,
                "list_date": pl.String,
                "delist_date": pl.String,
            },
        )


class _CalendarStub:
    def __init__(self, days: list[str]) -> None:
        self.days = days

    def list_trading_days(
        self, start: str, end: str, only_open: bool = True
    ) -> list[str]:
        _ = (start, end, only_open)
        return self.days


class _MetadataStub:
    def __init__(self, days: list[str], asset_class: str) -> None:
        self.calendar = _CalendarStub(days)
        self._instrument = _InstrumentStub(asset_class)

    def find_securities(self, **kwargs: Any) -> pl.DataFrame:
        return self._instrument.find_securities(**kwargs)

    @property
    def instrument(self) -> _InstrumentStub:
        return self._instrument


def _days() -> list[str]:
    return [d.isoformat() for d in (MON, TUE, WED, THU, FRI)]


def _service(
    asset_class: str = "stock",
) -> tuple[PriceCoverageAuditService, _MarketStub, _InstrumentStub]:
    market = _MarketStub(asset_class=asset_class)
    metadata = _MetadataStub(_days(), asset_class)
    service = PriceCoverageAuditService(
        market=market,  # ty: ignore[invalid-argument-type]
        metadata=metadata,  # ty: ignore[invalid-argument-type]
    )
    return service, market, metadata.instrument


class TestPriceCoverageAuditService:
    def test_stock_audit_attributes_suspension_and_passes(self) -> None:
        service, market, instrument = _service("stock")
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "stock")
        )
        # 名册必须取全量（is_active=None）——退市证券保留。
        assert instrument.seen_kwargs == {"asset_class": "stock", "is_active": None}
        assert "stock_bars:2024-01-01:2024-01-05" in market.calls
        assert report.session.gap_counts == {"suspended": 1}
        assert report.session.adj_factor_missing == 0
        assert report.passed

    def test_pre_era_monday_gap_lands_in_limitation(self) -> None:
        """MON 早于状态期起点（TUE）→ 缺日线时归因 pre_status_era 而非失败."""

        class _PreEraMarket(_MarketStub):
            def _stock_frame(self) -> pl.DataFrame:
                # 全市场首行自 TUE 起（MON 早于状态期起点）；WED 停牌。
                rows = [
                    (1, TUE, False, 1.0),
                    (1, WED, True, 1.0),
                    (1, THU, False, 1.0),
                    (1, FRI, False, 1.0),
                    (2, TUE, False, 1.0),
                ]
                return pl.DataFrame(
                    {
                        "instrument_id": [r[0] for r in rows],
                        "trade_date": [r[1] for r in rows],
                        "is_suspended": [r[2] for r in rows],
                        "adj_factor": [r[3] for r in rows],
                    },
                    schema={
                        "instrument_id": pl.Int64,
                        "trade_date": pl.Date,
                        "is_suspended": pl.Boolean,
                        "adj_factor": pl.Float64,
                    },
                )

        market = _PreEraMarket()
        metadata = _MetadataStub(_days(), "stock")
        service = PriceCoverageAuditService(
            market=market,  # ty: ignore[invalid-argument-type]
            metadata=metadata,  # ty: ignore[invalid-argument-type]
        )
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "stock")
        )
        assert report.session.gap_counts == {"suspended": 1, "pre_status_era": 2}
        assert report.passed

    def test_etf_path_uses_no_status_dataset_and_checks_adj_factor(self) -> None:
        service, market, instrument = _service("etf")
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "etf")
        )
        assert instrument.seen_kwargs == {"asset_class": "etf", "is_active": None}
        assert "etf_bars:2024-01-01:2024-01-05" in market.calls
        # WED 缺日线且无状态数据集 → 证据边界；adj_factor 缺证券 2 的 TUE → 缺口 1。
        assert report.session.gap_counts == {"no_status_dataset": 1}
        assert report.session.adj_factor_missing == 1
        assert not report.passed

    def test_report_dict_shape(self) -> None:
        service, _, _ = _service("stock")
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "stock", "daily", 5)
        )
        payload = report.to_dict()
        assert payload["asset_class"] == "stock"
        assert payload["window"] == ["2024-01-01", "2024-01-05"]
        assert payload["session"]["expected_sessions"] == 7
        assert payload["calendar"]["trading_days"] == 5
        assert payload["gap_counts"] == {"suspended": 1}
        assert payload["passed"] is True
        assert payload["gap_samples"][0]["ticker"] == "000001.SZ"
        assert payload["gap_samples"][0]["kind"] == "suspended"

    def test_missing_stock_rows_inside_status_era_fail_closed(self) -> None:
        """状态期已开始（MON 有证券 2），证券 1 缺 MON/TUE 行 → status_row_missing."""

        class _LeadingHoleMarket(_MarketStub):
            def _stock_frame(self) -> pl.DataFrame:
                rows = [
                    (1, WED, True, 1.0),
                    (1, THU, False, 1.0),
                    (1, FRI, False, 1.0),
                    (2, MON, False, 1.0),
                    (2, TUE, False, 1.0),
                ]
                return pl.DataFrame(
                    {
                        "instrument_id": [r[0] for r in rows],
                        "trade_date": [r[1] for r in rows],
                        "is_suspended": [r[2] for r in rows],
                        "adj_factor": [r[3] for r in rows],
                    },
                    schema={
                        "instrument_id": pl.Int64,
                        "trade_date": pl.Date,
                        "is_suspended": pl.Boolean,
                        "adj_factor": pl.Float64,
                    },
                )

        market = _LeadingHoleMarket()
        metadata = _MetadataStub(_days(), "stock")
        service = PriceCoverageAuditService(
            market=market,  # ty: ignore[invalid-argument-type]
            metadata=metadata,  # ty: ignore[invalid-argument-type]
        )
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "stock")
        )
        assert report.session.gap_counts == {
            "status_row_missing": 2,
            "suspended": 1,
        }
        assert report.session.failure_gaps == 2
        assert not report.passed

    def test_schemaless_empty_frames_produce_report_not_crash(self) -> None:
        """空窗读取的无列空帧补 schema 产出归因报告而非抛 ColumnNotFoundError."""

        class _SchemalessAllMarket(_MarketStub):
            def _stock_frame(self) -> pl.DataFrame:
                return pl.DataFrame()

        market = _SchemalessAllMarket()
        metadata = _MetadataStub(_days(), "stock")
        service = PriceCoverageAuditService(
            market=market,  # ty: ignore[invalid-argument-type]
            metadata=metadata,  # ty: ignore[invalid-argument-type]
        )
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "stock")
        )
        assert report.session.expected_sessions == 7
        assert report.session.gap_counts == {"no_status_dataset": 7}
        assert report.session.present_sessions == 0
        assert report.passed

    def test_rejects_unknown_asset_class_and_bad_window(self) -> None:
        service, _, _ = _service("stock")
        with pytest.raises(AppError, match="未知资产类"):
            service.run(PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "index"))
        with pytest.raises(AppError, match="end_date"):
            service.run(PriceCoverageAuditRequest("2024-01-05", "2024-01-01", "stock"))


class _CapitalStub:
    """CapitalStore 桩：moneyflow 业务键帧（Lake v2）."""

    def __init__(self, rows: list[tuple[int, date]] | None = None) -> None:
        self.calls: list[str] = []
        self._rows = rows

    def get_moneyflow(
        self,
        *,
        clock: QueryClock | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> pl.DataFrame:
        _ = clock
        self.calls.append(f"moneyflow:{start}:{end}")
        rows = (
            self._rows
            if self._rows is not None
            else [
                (1, MON),
                (1, THU),
                (1, FRI),
                (2, MON),
                (2, TUE),
            ]
        )
        return pl.DataFrame(
            {
                "instrument_id": [r[0] for r in rows],
                "trade_date": [r[1] for r in rows],
            },
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
        )


class TestCapitalDatasetAudit:
    """资金面数据集档位：moneyflow 复用 stock 网格，fund_share 落证据边界."""

    def test_moneyflow_reuses_stock_grid_and_status_attribution(self) -> None:
        market = _MarketStub(asset_class="stock")
        metadata = _MetadataStub(_days(), "stock")
        capital = _CapitalStub()
        service = PriceCoverageAuditService(
            market=market,  # ty: ignore[invalid-argument-type]
            metadata=metadata,  # ty: ignore[invalid-argument-type]
            capital=capital,  # ty: ignore[invalid-argument-type]
        )

        report = service.run(
            PriceCoverageAuditRequest(
                "2024-01-01", "2024-01-05", "stock", dataset="moneyflow"
            )
        )

        # 证券 1 缺 TUE（未停牌 → 失败缺口）与 WED（停牌 → 正常缺席）
        assert report.session.gap_counts == {
            "status_trading_no_bar": 1,
            "suspended": 1,
        }
        assert report.session.adj_factor_checked is False
        assert report.dataset == "moneyflow"
        assert capital.calls == ["moneyflow:2024-01-01:2024-01-05"]

    def test_moneyflow_without_capital_service_fails_loud(self) -> None:
        service, _, _ = _service("stock")
        with pytest.raises(AppError, match="capital"):
            service.run(
                PriceCoverageAuditRequest(
                    "2024-01-01", "2024-01-05", "stock", dataset="moneyflow"
                )
            )

    def test_fund_share_gaps_land_in_no_status_limitation(self) -> None:
        market = _MarketStub(asset_class="etf")
        metadata = _MetadataStub(_days(), "etf")
        service = PriceCoverageAuditService(
            market=market,  # ty: ignore[invalid-argument-type]
            metadata=metadata,  # ty: ignore[invalid-argument-type]
        )

        report = service.run(
            PriceCoverageAuditRequest(
                "2024-01-01", "2024-01-05", "etf", dataset="fund_share"
            )
        )

        assert report.session.expected_sessions == 7
        assert report.session.gap_counts == {"no_status_dataset": 4}
        assert report.session.limitation_gaps == 4
        assert report.session.failure_gaps == 0
        assert report.passed
        assert "fund_share:2024-01-01:2024-01-05" in market.calls

    def test_dataset_asset_class_combination_rejected(self) -> None:
        service, _, _ = _service("stock")
        with pytest.raises(AppError, match="不支持资产类"):
            service.run(
                PriceCoverageAuditRequest(
                    "2024-01-01", "2024-01-05", "etf", dataset="moneyflow"
                )
            )
        with pytest.raises(AppError, match="未知数据集档位"):
            service.run(
                PriceCoverageAuditRequest(
                    "2024-01-01", "2024-01-05", "stock", dataset="margin_trading"
                )
            )

    def test_daily_dataset_default_unchanged(self) -> None:
        market = _MarketStub(asset_class="stock")
        metadata = _MetadataStub(_days(), "stock")
        service = PriceCoverageAuditService(
            market=market,  # ty: ignore[invalid-argument-type]
            metadata=metadata,  # ty: ignore[invalid-argument-type]
        )
        report = service.run(
            PriceCoverageAuditRequest("2024-01-01", "2024-01-05", "stock")
        )
        assert report.dataset == "daily"
        assert report.to_dict()["dataset"] == "daily"
        assert report.session.adj_factor_checked is True
