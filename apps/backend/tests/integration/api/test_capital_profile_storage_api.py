"""个股资金画像：真实 Lake v2 存储→CapitalStore→facade→HTTP 契约."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.capital_profile import (
    CapitalProfileQueryFacade,
    CapitalProfileRequest,
)
from ditto_application.queries.dataset_coverage import DatasetCoverageQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_apps.api.routes.capital import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.models.capital import MarginBlock
from ditto_data.observability.metrics import register_metrics
from ditto_data.services.capital_store import CapitalStore
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability import (
    ObservabilityConfig,
    init,
    reset_for_testing,
)
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
)

_TRADING_DAYS = ["2026-10-26", "2026-10-27", "2026-10-28"]


@pytest.fixture(autouse=True)
def _ensure_data_metrics() -> None:
    """Register data histogram metrics before configure_metrics() in isolated shards."""
    reset_for_testing()
    register_metrics()
    init(
        ObservabilityConfig(environment=Environment.TESTING, pytest_running=True),
        force=True,
    )


class _StubCalendar:
    def list_trading_days(self, start: str, end: str) -> list[str]:
        return [d for d in _TRADING_DAYS if start <= d <= end]


def _make_store(tmp_path: Path, mode: str) -> tuple[CapitalStore, LakeV2Fixture]:
    fx = build_lake_fixture(tmp_path, name=f"cap_{mode}")
    seed_weekday_calendar(fx.reference_store, date(2026, 10, 1), date(2026, 11, 5))
    seed_instruments(
        fx.reference_store, [1], asset_class="stock", ts_codes={1: "000001.SZ"}
    )

    if mode != "empty":
        fx.writer.write_partition(
            "eq_moneyflow_daily",
            pl.DataFrame(
                {
                    "instrument_id": [1],
                    "trade_date": [date(2026, 10, 26)],
                    "ticker": ["000001.SZ"],
                    "source_caliber": ["tushare"],
                    "net_amount": [123.4],
                    "buy_elg_amount": [100.0],
                    "sell_elg_amount": [50.0],
                    "buy_lg_amount": [200.0],
                    "sell_lg_amount": [150.0],
                    "buy_md_amount": [80.0],
                    "sell_md_amount": [60.0],
                    "buy_sm_amount": [40.0],
                    "sell_sm_amount": [36.6],
                    "net_amount_rate": [0.05],
                }
            ),
            partition_key="2026",
        )
        fx.writer.write_partition(
            "eq_dragon_tiger_inst_daily",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1, 1],
                    "trade_date": [date(2026, 10, 26)] * 3,
                    "ticker": ["000001.SZ"] * 3,
                    "side": ["0", "0", "0"],
                    "seat_name": ["机构专用1", "机构专用2", "机构专用3"],
                    "reason": ["日涨幅偏离值达到7%"] * 3,
                    "buy_amount": [1000.0, 2000.0, 2000.0],
                    "sell_amount": [None, None, None],
                    "net_buy_amount": [1000.0, 2000.0, 2000.0],
                },
                schema_overrides={
                    "buy_amount": pl.Float64,
                    "sell_amount": pl.Float64,
                    "net_buy_amount": pl.Float64,
                },
            ),
            partition_key="2026",
        )
    # Two margin rows (10-26 null balance, 10-27 1.0) in eq_margin_daily
    # + one pledge row (10-16 with 9.63%) in corp_equity_pledge_weekly.
    margin_rows = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 10, 26), date(2026, 10, 27)],
            "ticker": ["000001.SZ", "000001.SZ"],
            "margin_buy_balance": [None, 1.0],
            "short_sell_balance": [2.0, None],
            "margin_buy_amount": [None, 3.0],
            "short_sell_volume": [None, 4.0],
        },
        schema_overrides={
            "margin_buy_balance": pl.Float64,
            "short_sell_balance": pl.Float64,
            "margin_buy_amount": pl.Float64,
            "short_sell_volume": pl.Float64,
        },
    )
    fx.writer.write_partition(
        "eq_margin_daily",
        margin_rows,
        partition_key="2026",
    )
    if mode == "stored":
        pledge_rows = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 10, 16)],
                "ticker": ["000001.SZ"],
                "pledge_ratio": [0.0963],
                "total_shares": [1000.0],
            },
            schema_overrides={
                "pledge_ratio": pl.Float64,
                "total_shares": pl.Float64,
            },
        )
        fx.writer.write_partition(
            "corp_equity_pledge_weekly",
            pledge_rows,
            partition_key="2026",
        )
    return CapitalStore(lake_query=fx.lake_query, catalog_store=fx.catalog_store), fx


def _build_capital_test_app(
    profile_facade: CapitalProfileQueryFacade,
    metadata_facade: MetadataQueryFacade,
):
    class TestProvider(Provider):
        scope = Scope.REQUEST

        @provide
        def profile(self) -> CapitalProfileQueryFacade:
            return profile_facade

        @provide
        def coverage(self) -> DatasetCoverageQueryFacade:
            return DatasetCoverageQueryFacade()

        @provide
        def metadata(self) -> MetadataQueryFacade:
            return metadata_facade

    container = make_async_container(TestProvider())
    app = FastAPI()
    configure_exception_handlers(app)
    setup_dishka(container, app)
    app.include_router(router, prefix="/api/v1")
    return app, container


def _assert_profile_mode_payload(payload: dict, mode: str) -> None:
    pledge = payload["pledge_ratio"]
    if mode == "stored":
        assert pledge["latest"]["report_date"] == "2026-10-16"
        assert pledge["latest"]["pledge_ratio"] == pytest.approx(0.0963)
        assert payload["moneyflow"]["rows"][0]["net_mf_amount"] == 123.4
        assert payload["moneyflow"]["latest_trade_date"] == "2026-10-26"
        assert payload["moneyflow"]["read_semantics"] == "latest_available"
        assert payload["top_list"]["rows"][0]["reason"] == "日涨幅偏离值达到7%"
        seats = payload["top_inst"]["rows"]
        assert sorted(row["buy"] for row in seats) == [1000.0, 2000.0, 2000.0]
        assert all(row["sell"] is None for row in seats)
        by_day = {row["trade_date"]: row for row in payload["margin_trading"]["rows"]}
        assert by_day["2026-10-26"]["margin_buy_balance"] is None
        assert by_day["2026-10-27"]["margin_buy_balance"] == 1.0
        assert payload["margin_trading"]["read_semantics"] == "latest_available"
    else:
        assert pledge["latest"] is None
        for block in ("moneyflow", "top_list", "top_inst"):
            assert payload[block]["rows"] == []
            assert payload[block]["latest_trade_date"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "clock"),
    [("stored", None), ("empty", None), ("stored", "09:49"), ("stored", "09:50")],
)
async def test_capital_profile_preserves_window_and_dated_pledge(
    tmp_path: Path, mode: str, clock: str | None, monkeypatch, time_machine
) -> None:
    capital_store, fx = _make_store(tmp_path, mode)
    capital_facade = CapitalQueryFacade(
        capital_store=capital_store, lake_market=fx.lake_market
    )
    profile_facade = CapitalProfileQueryFacade(
        capital=capital_facade, calendar=_StubCalendar()
    )
    metadata_facade = MagicMock(spec=MetadataQueryFacade)
    metadata_facade.resolve_instrument_identifier.return_value = 1
    if clock is not None:
        monkeypatch.setenv("DITTO_MARGIN_FIRST_FETCH_EFFECTIVE_ON", "2026-10-29")
        time_machine.move_to(f"2026-10-29T{clock}:00+08:00", tick=False)
        metadata_facade.calendar_status.return_value = "open"
        metadata_facade.previous_session_or_gap.side_effect = [
            (date(2026, 10, 28), True),
            (date(2026, 10, 27), True),
        ]

    app, container = _build_capital_test_app(profile_facade, metadata_facade)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                "/api/v1/instruments/1/capital-profile",
                params={
                    "start_date": "2026-10-26",
                    "end_date": "2026-10-28",
                    "allow_experimental_data": "true",
                },
            )
        assert response.status_code == 200, response.text
        payload = response.json()["data"]
        assert payload["instrument_id"] == 1
        assert payload["window"] == {"start": "2026-10-26", "end": "2026-10-28"}
        pledge = payload["pledge_ratio"]
        assert pledge["as_of_date"] == "2026-10-28"
        assert pledge["expected_report_date"] == "2026-10-23"
        assert pledge["read_semantics"] == "pit_asof"
        _assert_profile_mode_payload(payload, mode)
        assert payload["margin_trading"]["pending_trade_dates"] == (
            [] if clock == "09:49" else ["2026-10-28"]
        )
        for block in ("moneyflow", "top_list", "top_inst", "margin_trading"):
            assert payload[block]["data_coverage"]["dataset"] == (
                "margin_trading" if block == "margin_trading" else block
            )
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_capital_profile_requires_experimental_gate(tmp_path: Path) -> None:
    capital_store, fx = _make_store(tmp_path, "stored")
    profile_facade = CapitalProfileQueryFacade(
        capital=CapitalQueryFacade(
            capital_store=capital_store, lake_market=fx.lake_market
        ),
        calendar=_StubCalendar(),
    )
    result = profile_facade.get_profile(
        CapitalProfileRequest(
            instrument_id=1,
            start=date(2026, 10, 26),
            end=date(2026, 10, 28),
            allow_experimental_data=True,
        )
    )
    with pytest.raises(Exception, match="experimental") as exc_info:
        profile_facade.get_profile(
            CapitalProfileRequest(
                instrument_id=1,
                start=date(2026, 10, 26),
                end=date(2026, 10, 28),
            )
        )
    assert result.moneyflow.latest_trade_date == "2026-10-26"
    assert "experimental" in str(exc_info.value)


@pytest.mark.asyncio
async def test_capital_profile_window_validation(tmp_path: Path) -> None:
    """F8: 倒挂窗口 422,不冒充全空 200."""
    capital_store, fx = _make_store(tmp_path, "stored")
    profile_facade = CapitalProfileQueryFacade(
        capital=CapitalQueryFacade(
            capital_store=capital_store, lake_market=fx.lake_market
        ),
        calendar=_StubCalendar(),
    )
    metadata_facade = MagicMock(spec=MetadataQueryFacade)
    metadata_facade.resolve_instrument_identifier.return_value = 1

    app, container = _build_capital_test_app(profile_facade, metadata_facade)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                "/api/v1/instruments/1/capital-profile",
                params={
                    "start_date": "2026-10-28",
                    "end_date": "2026-10-26",
                    "allow_experimental_data": "true",
                },
            )
        assert response.status_code in (400, 422), response.text
    finally:
        await container.close()


def test_margin_pending_excludes_future_sessions() -> None:
    """F3: today 上界把未来交易日排除在待补之外."""
    from datetime import date as date_type

    from ditto_application.queries.capital_profile import (
        CapitalProfileQueryFacade as F,
    )

    rows = pl.DataFrame({"trade_date": ["2026-10-26"]})
    facade = F(capital=MagicMock(), calendar=_StubCalendar())
    pending = facade._margin_pending_dates(
        rows, "2026-10-26", "2026-10-28", today=date_type(2026, 10, 27)
    )
    assert pending == ("2026-10-27",)


def test_margin_block_model_defaults() -> None:
    """margin 块默认承诺文案＋待补空列表（语义声明随响应传播）."""
    block = MarginBlock()
    assert block.freshness_promise.startswith("交易所于下一交易日开市前")
    assert block.pending_trade_dates == []
    assert block.read_semantics == "latest_available"
