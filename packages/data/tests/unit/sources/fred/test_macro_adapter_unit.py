"""Tests for MacroFredAdapter."""

from __future__ import annotations

import datetime

import httpx
import pytest
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.schemas.macro_schemas import MACRO_INDICATOR_SOURCE_SCHEMA


class TestMacroFredAdapter:
    """Tests for MacroFredAdapter."""

    def test_fetch_indicators_returns_correct_schema(self, respx_mock) -> None:
        """返回符合 MACRO_INDICATOR_SOURCE_SCHEMA 的 DataFrame."""
        # Arrange
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "UNRATE",
                    "observations": [
                        {
                            "realtime_start": "2024-02-01",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-01",
                            "value": "3.7",
                        },
                    ],
                },
            )
        )

        # Act
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_UNRATE"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        # Assert - check schema columns
        expected_columns = set(MACRO_INDICATOR_SOURCE_SCHEMA.schema.keys())
        assert set(result.columns) == expected_columns

    def test_fetch_indicators_uses_provider_vintage_start_as_knowledge_date(
        self, respx_mock
    ) -> None:
        """Current-vintage fetches cannot predate the provider vintage start."""
        # Arrange
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "UNRATE",
                    "observations": [
                        {
                            "realtime_start": "2024-02-02",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-01",
                            "value": "3.7",
                        },
                    ],
                },
            )
        )

        # Act
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_UNRATE"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        # The January observation was not public until February 2.
        import datetime

        assert result["knowledge_date"][0] == datetime.date(2024, 2, 2)

    def test_fetch_indicators_unknown_code_skipped(self, respx_mock) -> None:
        """未知指标代码被跳过."""
        # Arrange - no mock needed as it should skip

        # Act
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["UNKNOWN_CODE"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        # Assert - empty dataframe with correct schema
        assert result.height == 0
        assert set(result.columns) == set(MACRO_INDICATOR_SOURCE_SCHEMA.schema.keys())

    def test_fetch_multiple_indicators(self, respx_mock) -> None:
        """获取多个指标."""
        # Arrange
        call_count = 0

        def side_effect(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            series_id = dict(request.url.params).get("series_id", "UNKNOWN")
            return httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": series_id,
                    "observations": [
                        {
                            "realtime_start": "2024-02-01",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-01",
                            "value": "100",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )

        # Act
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_UNRATE", "US_PAYEMS"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        # Assert
        assert call_count == 2
        assert result.height == 2

    def test_fetch_indicators_empty_response(self, respx_mock) -> None:
        """空响应返回空 DataFrame."""
        # Arrange
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "UNRATE",
                    "observations": [],
                },
            )
        )

        # Act
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_UNRATE"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        # Assert
        assert result.height == 0


class TestMacroFredAdapterRealtimePit:
    """F2-#2: ALFRED realtime PIT 语义（仅 need_pit 指标启用真正 PIT）。"""

    def test_need_pit_indicator_passes_realtime_and_uses_vintage_start(
        self, respx_mock
    ) -> None:
        """ALFRED provides the exact date on which the selected vintage appeared."""
        import datetime

        captured: dict[str, str] = {}

        def side_effect(request: httpx.Request) -> httpx.Response:
            captured.update(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-04-01",
                    "series_id": "CPIAUCSL",
                    "observations": [
                        {
                            "realtime_start": "2024-02-15",
                            "realtime_end": "9999-12-31",
                            "date": "2024-01-01",
                            "value": "3.1",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )

        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_CPI_INDEX"],  # need_pit=True
            start_date="2024-01-01",
            end_date="2024-03-31",
            realtime_end="2024-04-01",
        )

        # realtime_end 透传给 FRED API；未显式给 realtime_start 时不以观察
        # 起点裁剪 realtime 窗口（公开日早于观察窗口起点的修订行必须参与
        # as-of 折叠，不得整行排除）
        assert captured.get("realtime_end") == "2024-04-01"
        assert "realtime_start" not in captured
        assert result["knowledge_date"][0] == datetime.date(2024, 2, 15)

    def test_non_revising_indicator_still_respects_publication_time(
        self, respx_mock
    ) -> None:
        """Revision policy never permits visibility before first publication."""
        import datetime

        captured: dict[str, str] = {}

        def side_effect(request: httpx.Request) -> httpx.Response:
            captured.update(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "UNRATE",
                    "observations": [
                        {
                            "realtime_start": "2024-02-02",
                            "realtime_end": "9999-12-31",
                            "date": "2024-01-01",
                            "value": "3.7",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )

        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_UNRATE"],  # need_pit=False
            start_date="2024-01-01",
            end_date="2024-03-31",
            realtime_end="2024-04-01",
        )

        assert captured.get("realtime_end") == "2024-04-01"
        assert result["knowledge_date"][0] == datetime.date(2024, 2, 2)

    def test_need_pit_dedupes_revisions_takes_latest_as_of(self, respx_mock) -> None:
        """realtime 模式下同一 date 多版本（修订）取 realtime_start<=T 最新版本."""
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-04-01",
                    "series_id": "CPIAUCSL",
                    "observations": [
                        {  # 初值
                            "realtime_start": "2024-02-15",
                            "realtime_end": "2024-03-15",
                            "date": "2024-01-01",
                            "value": "3.1",
                        },
                        {  # 修订值
                            "realtime_start": "2024-03-15",
                            "realtime_end": "9999-12-31",
                            "date": "2024-01-01",
                            "value": "3.2",
                        },
                    ],
                },
            )
        )

        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_CPI_INDEX"],  # need_pit=True
            start_date="2024-01-01",
            end_date="2024-03-31",
            realtime_end="2024-04-01",
        )

        # 去重为一行，取修订后最新值及其实际公开日
        assert result.height == 1
        assert result["value"][0] == 3.2
        assert result["knowledge_date"][0] == datetime.date(2024, 3, 15)

    def test_need_pit_without_realtime_uses_current_vintage_start(
        self, respx_mock
    ) -> None:
        """Current-vintage fallback remains fail-closed for historical queries."""
        import datetime

        captured: dict[str, str] = {}

        def side_effect(request: httpx.Request) -> httpx.Response:
            captured.update(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "CPIAUCSL",
                    "observations": [
                        {
                            "realtime_start": "2024-02-15",
                            "realtime_end": "9999-12-31",
                            "date": "2024-01-01",
                            "value": "3.1",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )

        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_CPI_INDEX"],  # need_pit=True 但不传 realtime
            start_date="2024-01-01",
            end_date="2024-03-31",
        )

        assert "realtime_end" not in captured
        assert result["knowledge_date"][0] == datetime.date(2024, 2, 15)


class TestNullValueFilter:
    """#658 批次4a correctness F3：null 观测值行丢弃的回归锁."""

    def test_null_value_rows_dropped_others_kept(self, respx_mock) -> None:
        """默认模式：value=null('.')行整行丢弃，有值行保留（无观测≠0）."""
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2026-01-01",
                    "realtime_end": "2026-12-31",
                    "series_id": "GASREGW",
                    "observations": [
                        {
                            "realtime_start": "2026-03-02",
                            "realtime_end": "9999-12-31",
                            "date": "2026-02-23",
                            "value": ".",  # FRED 缺测形态
                        },
                        {
                            "realtime_start": "2026-03-02",
                            "realtime_end": "9999-12-31",
                            "date": "2026-03-02",
                            "value": "3.15",
                        },
                    ],
                },
            )
        )
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["COMMOD_GASREGW"],
            start_date="2026-02-01",
            end_date="2026-03-31",
        )
        assert result.height == 1
        assert result["date"].to_list() == [datetime.date(2026, 3, 2)]

    def test_latest_null_vintage_not_replaced_by_earlier_value(
        self, respx_mock
    ) -> None:
        """ALFRED：最新 vintage 为 null 时不回退早 vintage 值（防错值）."""
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2026-12-31",
                    "series_id": "UNRATE",
                    "observations": [
                        {
                            "realtime_start": "2024-02-01",
                            "realtime_end": "2024-03-01",
                            "date": "2024-01-01",
                            "value": "3.7",  # 早 vintage 有值
                        },
                        {
                            "realtime_start": "2024-03-01",
                            "realtime_end": "9999-12-31",
                            "date": "2024-01-01",
                            "value": ".",  # 修订后缺测——最新 vintage
                        },
                    ],
                },
            )
        )
        adapter = MacroFredAdapter(api_key="test_key")
        result = adapter.fetch_indicators(
            codes=["US_UNRATE"],
            start_date="2024-01-01",
            end_date="2024-12-31",
            realtime_end="2024-06-01",
        )
        # 折叠取最新 vintage(null)→过滤后无行；绝不输出早 vintage 的 3.7。
        assert result.height == 0


class TestFredV2ExtensionsAndFullAlfredVintages:
    """Data Layer v2: 6 new FRED indicators + 9 ALFRED full-vintage series."""

    def test_v2_indicators_registered_and_nine_pit_series(self) -> None:
        from ditto_data.catalog.macro_indicators import FRED_INDICATORS

        expected_new = {
            "US_FED_BALANCE_SHEET": ("WALCL", False),
            "US_TREASURY_TGA": ("WTREGEN", False),
            "US_FED_ON_RRP": ("RRPONTSYD", False),
            "US_TIPS_REAL_YIELD_10Y": ("DFII10", False),
            "US_CHICAGO_NFCI": ("NFCI", False),
            "US_INITIAL_CLAIMS": ("ICSA", True),
        }
        for code, (series_id, need_pit) in expected_new.items():
            ind = FRED_INDICATORS[code]
            assert ind.series_id == series_id
            assert ind.need_pit is need_pit

        pit_codes = {code for code, ind in FRED_INDICATORS.items() if ind.need_pit}
        assert len(pit_codes) == 11
        assert {"US_INITIAL_CLAIMS", "US_INDPRO", "US_RETAIL_SALES"}.issubset(pit_codes)

    def test_fetch_alfred_vintages_preserves_all_revisions_with_1776_window(
        self, respx_mock
    ) -> None:
        captured: dict[str, str] = {}

        def side_effect(request: httpx.Request) -> httpx.Response:
            captured.update(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "realtime_start": "1776-07-04",
                    "realtime_end": "9999-12-31",
                    "series_id": "ICSA",
                    "observations": [
                        {
                            "realtime_start": "2026-05-07",
                            "realtime_end": "2026-05-13",
                            "date": "2026-05-02",
                            "value": "210000",
                        },
                        {
                            "realtime_start": "2026-05-14",
                            "realtime_end": "9999-12-31",
                            "date": "2026-05-02",
                            "value": "215000",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )
        adapter = MacroFredAdapter(api_key="test_key")
        vintages = adapter.fetch_alfred_vintages(
            codes=["US_INITIAL_CLAIMS"],
            start_date="2026-05-01",
            end_date="2026-05-31",
        )
        assert captured.get("realtime_start") == "1776-07-04"
        assert captured.get("realtime_end") == "9999-12-31"
        assert vintages.height == 2
        assert vintages["realtime_start"].to_list() == [
            datetime.date(2026, 5, 7),
            datetime.date(2026, 5, 14),
        ]
        assert vintages["value"].to_list() == [210000.0, 215000.0]
        assert vintages["is_pit_revised"].to_list() == [True, True]

    def test_fetch_alfred_vintages_retains_null_retractions_and_non_daily_realtime(
        self, respx_mock
    ) -> None:
        """Retracted '.' vintages stay for need_pit; weekly series query ALFRED."""
        seen_params: dict[str, dict[str, str]] = {}

        def side_effect(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            series_id = params["series_id"]
            seen_params[series_id] = params
            if series_id == "CPIAUCSL":
                obs = [
                    {
                        "realtime_start": "2026-06-05",
                        "realtime_end": "2026-06-07",
                        "date": "2026-05-01",
                        "value": "315.1",
                    },
                    {
                        "realtime_start": "2026-06-08",
                        "realtime_end": "9999-12-31",
                        "date": "2026-05-01",
                        "value": ".",  # Retracted vintage
                    },
                ]
            else:
                # WALCL (US_FED_BALANCE_SHEET): weekly, need_pit=False
                obs = [
                    {
                        "realtime_start": "2026-06-05",
                        "realtime_end": "9999-12-31",
                        "date": "2026-06-03",
                        "value": "6800000",
                    }
                ]
            return httpx.Response(
                200,
                json={
                    "realtime_start": "1776-07-04",
                    "realtime_end": "9999-12-31",
                    "series_id": series_id,
                    "observations": obs,
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )
        adapter = MacroFredAdapter(api_key="test_key")
        frame = adapter.fetch_alfred_vintages(
            codes=["US_CPI_INDEX", "US_FED_BALANCE_SHEET"],
            start_date="2026-05-01",
            end_date="2026-06-10",
        )

        # Weekly non-PIT series MUST still query ALFRED for true realtime_start
        assert seen_params["WALCL"].get("realtime_start") == "1776-07-04"
        cpi_rows = frame.filter(frame["indicator_code"] == "US_CPI_INDEX").sort(
            "realtime_start"
        )
        assert cpi_rows["value"].to_list() == [315.1, None]
        walcl_rows = frame.filter(frame["indicator_code"] == "US_FED_BALANCE_SHEET")
        assert walcl_rows["obs_date"].to_list() == [datetime.date(2026, 6, 3)]
        assert walcl_rows["realtime_start"].to_list() == [datetime.date(2026, 6, 5)]

    def test_fetch_alfred_vintages_recovers_from_vintage_cap_via_start_clamp(
        self, respx_mock
    ) -> None:
        """Daily series with >2000 vintages since 1776 recover via start_date clamp."""
        seen_rt_starts: list[str] = []

        def side_effect(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            rt_start = params.get("realtime_start", "")
            seen_rt_starts.append(rt_start)
            if rt_start == "1776-07-04":
                return httpx.Response(
                    400,
                    json={
                        "error_code": 400,
                        "error_message": (
                            "Bad Request.  There are 5175 vintage dates in the "
                            "specified real-time period: 1776-07-04 to 9999-12-31. "
                            "This exceeds the maximum number of vintage dates "
                            "allowed for this file type (2000)."
                        ),
                    },
                )
            return httpx.Response(
                200,
                json={
                    "realtime_start": rt_start,
                    "realtime_end": "9999-12-31",
                    "series_id": "DGS10",
                    "observations": [
                        {
                            "realtime_start": "2026-01-05",
                            "realtime_end": "9999-12-31",
                            "date": "2026-01-02",
                            "value": "4.50",
                        },
                        {
                            "realtime_start": "2026-12-18",
                            "realtime_end": "9999-12-31",
                            "date": "2026-12-17",
                            "value": "4.90",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )
        adapter = MacroFredAdapter(api_key="secret_test_key_xyz")
        frame = adapter.fetch_alfred_vintages(
            codes=["US_BOND_YIELD_10Y"],
            start_date="2026-01-01",
            end_date="2026-12-19",
        )
        assert seen_rt_starts == ["1776-07-04", "2026-01-01"]
        assert frame.height == 2
        assert frame["unit"].to_list() == ["decimal_rate", "decimal_rate"]
        assert frame["value"].to_list() == pytest.approx([0.045, 0.049])
        assert frame["realtime_start"].to_list() == [
            datetime.date(2026, 1, 5),
            datetime.date(2026, 12, 18),
        ]

    def test_fetch_alfred_vintages_chunks_multi_decade_without_pseudo_vintages(
        self, respx_mock
    ) -> None:
        """Chunk >2000-vintage windows and coalesce boundary carry-over rows."""
        # Build 2100 synthetic vintage dates so two chunks are needed (1800 + 300)
        base = datetime.date(2015, 1, 2)
        all_vintages = [
            (base + datetime.timedelta(days=i)).isoformat() for i in range(2100)
        ]
        chunk2_start = all_vintages[1800]

        respx_mock.get("https://api.stlouisfed.org/fred/series/vintagedates").mock(
            return_value=httpx.Response(200, json={"vintage_dates": all_vintages})
        )

        def obs_side_effect(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            rt_start = params.get("realtime_start", "")
            rt_end = params.get("realtime_end", "")
            # Reject both unclamped 1776 and clamped 2015..9999 single-shot requests
            if rt_start == "1776-07-04" or (
                rt_start == "2015-01-01" and rt_end == "9999-12-31"
            ):
                return httpx.Response(
                    400,
                    json={
                        "error_code": 400,
                        "error_message": (
                            "There are 2100 vintage dates in the specified "
                            "real-time period. This exceeds the maximum number "
                            "of vintage dates allowed (2000)."
                        ),
                    },
                )
            if rt_start == all_vintages[0]:
                return httpx.Response(
                    200,
                    json={
                        "observations": [
                            {
                                "realtime_start": "2015-01-05",
                                "realtime_end": all_vintages[1799],
                                "date": "2015-01-02",
                                "value": "2.10",
                            },
                        ]
                    },
                )
            # Chunk 2: boundary carry-over of 2015-01-02 + new 2020-01-10 obs
            return httpx.Response(
                200,
                json={
                    "observations": [
                        {
                            "realtime_start": chunk2_start,
                            "realtime_end": "9999-12-31",
                            "date": "2015-01-02",
                            "value": "2.10",  # Carry-over -> coalesce, not duplicate
                        },
                        {
                            "realtime_start": all_vintages[1850],
                            "realtime_end": "9999-12-31",
                            "date": "2020-01-10",
                            "value": "1.80",
                        },
                    ]
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=obs_side_effect
        )
        adapter = MacroFredAdapter(api_key="secret_test_key_xyz")
        frame = adapter.fetch_alfred_vintages(
            codes=["US_BOND_YIELD_10Y"],
            start_date="2015-01-01",
            end_date="2020-12-31",
        )
        # Carry-over coalesced -> 2015-01-02 retains only its initial realtime_start
        obs_2015 = frame.filter(frame["obs_date"] == datetime.date(2015, 1, 2))
        assert obs_2015.height == 1
        assert obs_2015["realtime_start"].to_list() == [datetime.date(2015, 1, 5)]
        assert obs_2015["realtime_end"].to_list() == [datetime.date(9999, 12, 31)]
        assert frame.height == 2
        assert frame["value"].to_list() == pytest.approx([0.021, 0.018])

    def test_fred_client_redacts_api_key_in_http_error_details(
        self, respx_mock
    ) -> None:
        """HTTP error details must never expose the FRED api_key query parameter."""
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                400,
                json={
                    "error_code": 400,
                    "error_message": "Bad Request. Invalid series.",
                },
            )
        )
        adapter = MacroFredAdapter(api_key="super_secret_fred_key_999")
        with pytest.raises(Exception) as exc_info:
            adapter.fetch_alfred_vintages(
                codes=["US_BOND_YIELD_10Y"],
                start_date="2026-01-01",
                end_date="2026-12-19",
            )
        assert "super_secret_fred_key_999" not in str(exc_info.value)
        assert "super_secret_fred_key_999" not in str(
            getattr(exc_info.value, "details", {})
        )

    def test_alfred_chunk_coalescing_preserves_non_contiguous_republication_and_gaps(
        self, respx_mock
    ) -> None:
        """Non-contiguous re-appearance stays split; gap uses next_start - 1d."""
        # Create 1805 vintage dates with a 3-day weekend gap between [1799] and [1800].
        base = datetime.date(2015, 1, 2)
        chunk1_dates = [
            (base + datetime.timedelta(days=i)).isoformat() for i in range(1800)
        ]
        # 3-day gap: chunk1 ends at day 1799, chunk2 starts at day 1803.
        chunk2_dates = [
            (base + datetime.timedelta(days=1803 + i)).isoformat() for i in range(5)
        ]
        all_vintages = chunk1_dates + chunk2_dates
        chunk2_start = chunk2_dates[0]
        expected_win1_end = (
            datetime.date.fromisoformat(chunk2_start) - datetime.timedelta(days=1)
        ).isoformat()
        seen_win_ends: list[str] = []

        respx_mock.get("https://api.stlouisfed.org/fred/series/vintagedates").mock(
            return_value=httpx.Response(200, json={"vintage_dates": all_vintages})
        )

        def obs_side_effect(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            rt_start = params.get("realtime_start", "")
            rt_end = params.get("realtime_end", "")
            if rt_start == "1776-07-04" or (
                rt_start == "2015-01-01" and rt_end == "9999-12-31"
            ):
                return httpx.Response(
                    400,
                    json={
                        "error_code": 400,
                        "error_message": "exceeds the maximum number of vintage dates",
                    },
                )
            seen_win_ends.append(rt_end)
            if rt_start == all_vintages[0]:
                return httpx.Response(
                    200,
                    json={
                        "observations": [
                            {
                                # Retracted in 2016, NOT contiguous with chunk2_start!
                                "realtime_start": "2015-01-05",
                                "realtime_end": "2016-05-31",
                                "date": "2015-01-02",
                                "value": "2.10",
                            },
                            {
                                # Revised at chunk2_start: win1_end == chunk2_start-1d
                                "realtime_start": chunk1_dates[-1],
                                "realtime_end": expected_win1_end,
                                "date": "2019-12-05",
                                "value": "1.80",
                            },
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "observations": [
                        {
                            # Re-published after 3-year absence: must stay separate
                            "realtime_start": chunk2_start,
                            "realtime_end": "9999-12-31",
                            "date": "2015-01-02",
                            "value": "2.10",
                        },
                        {
                            "realtime_start": chunk2_start,
                            "realtime_end": "9999-12-31",
                            "date": "2019-12-05",
                            "value": "1.85",
                        },
                    ]
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=obs_side_effect
        )
        adapter = MacroFredAdapter(api_key="test_key")
        frame = adapter.fetch_alfred_vintages(
            codes=["US_BOND_YIELD_10Y"],
            start_date="2015-01-01",
            end_date="2020-12-31",
        )
        assert seen_win_ends == [expected_win1_end, "9999-12-31"]
        repub = frame.filter(frame["obs_date"] == datetime.date(2015, 1, 2)).sort(
            "realtime_start"
        )
        assert repub.height == 2
        assert repub["realtime_end"].to_list() == [
            datetime.date(2016, 5, 31),
            datetime.date(9999, 12, 31),
        ]
        revised = frame.filter(frame["obs_date"] == datetime.date(2019, 12, 5)).sort(
            "realtime_start"
        )
        assert revised.height == 2
        assert revised["realtime_end"].to_list()[0] == datetime.date.fromisoformat(
            expected_win1_end
        )

    def test_fetch_alfred_vintages_returns_empty_when_start_date_after_realtime_end(
        self, respx_mock
    ) -> None:
        """Inverted range (start_date > realtime_end) returns empty without 400."""
        seen_calls: list[tuple[str, str]] = []

        def side_effect(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            seen_calls.append(
                (params.get("realtime_start", ""), params.get("realtime_end", ""))
            )
            return httpx.Response(
                400,
                json={
                    "error_code": 400,
                    "error_message": "exceeds the maximum number of vintage dates",
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )
        adapter = MacroFredAdapter(api_key="test_key")
        frame = adapter.fetch_alfred_vintages(
            codes=["US_BOND_YIELD_10Y"],
            start_date="2026-01-01",
            end_date="2026-12-31",
            realtime_start="1776-07-04",
            realtime_end="2025-12-31",
        )
        assert frame.is_empty()
        assert seen_calls == [("1776-07-04", "2025-12-31")]
