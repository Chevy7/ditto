"""ETFTushareAdapter universe 边界测试（#513）.

fund_daily/fund_adj/fund_nav 的全市场响应会混入 LOF 等非 ETF 品种
（Tushare #1891），adapter 统一按 etf_basic universe 交集过滤（按日）
并拒绝非 universe 标的（按标的）。
"""

from __future__ import annotations

from datetime import date
from re import escape
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_data.errors.network import SourceFetchError
from ditto_data.sources.tushare.adapters.etf import ETFTushareAdapter

_ETF = "510300.SH"
_ETF_2 = "159915.SZ"
_LOF = "160707.SZ"


def _etf_basic_response() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts_code": [_ETF, _ETF_2],
            "csname": ["沪深300ETF", "创业板ETF"],
            "list_date": ["20120504", "20110909"],
            "list_status": ["L", "L"],
            "index_code": ["000300.SH", "399006.SZ"],
            "etf_type": ["指数型", "指数型"],
        }
    )


def _fund_daily_response() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts_code": [_ETF, _LOF, _ETF_2],
            "trade_date": ["20240329"] * 3,
            "open": [4.0, 1.0, 2.0],
            "high": [4.1, 1.1, 2.1],
            "low": [3.9, 0.9, 1.9],
            "close": [4.05, 1.05, 2.05],
            "pre_close": [4.0, 1.0, 2.0],
            "vol": [1000.0, 10.0, 500.0],
            "amount": [4000.0, 10.0, 1000.0],
            "pct_chg": [1.25, 5.0, 2.5],
        }
    )


def _client_mock(mocker, responses: dict[str, pl.DataFrame]):
    client = mocker.Mock()
    client.query.side_effect = lambda **kw: responses[kw["api_name"]]
    return client


@pytest.mark.pit
@pytest.mark.parametrize(("end", "expected"), [("2014-01-15", 0), ("2014-01-16", 1)])
def test_fund_dividend_uses_trading_identity_and_later_publication(
    mocker, end, expected
):
    client = _client_mock(
        mocker,
        {
            "etf_basic": _etf_basic_response(),
            "fund_div": pl.DataFrame(
                {
                    "ts_code": [_ETF],
                    "ann_date": ["20140115"],
                    "imp_anndate": ["20140116"],
                    "div_proc": ["实施"],
                    "record_date": ["20140120"],
                    "ex_date": ["20140121"],
                    "pay_date": ["20140127"],
                    "div_cash": [0.048],
                    "net_ex_date": ["20140121"],
                    "base_unit": [30878.6075],
                }
            ),
        },
    )
    frame = ETFTushareAdapter(_client=client).fetch_etf_dividend(
        source_ticker=_ETF, start_date="2014-01-01", end_date=end
    )
    assert frame.height == expected
    if expected:
        row = frame.row(0, named=True)
        assert row["source_ticker"] == _ETF
        assert row["gross_dividend_per_share"] == 0.048
        assert row["stock_dividend_ratio"] == 0
        assert row["net_ex_date"] == date(2014, 1, 21)
        assert row["base_unit"] == 30878.6075
        assert row["knowledge_date"] == row["effective_from"] == date(2014, 1, 16)
        assert (row["record_date"], row["ex_dividend_date"], row["pay_date"]) == (
            date(2014, 1, 20),
            date(2014, 1, 21),
            date(2014, 1, 27),
        )


@pytest.mark.pit
def test_fund_dividend_collapsed_pair_keeps_valued_row(mocker):
    """#1942 行对回归保险：仅新列异值的行对保有值行（票 local-022）。"""
    client = _client_mock(
        mocker,
        {
            "etf_basic": _etf_basic_response(),
            "fund_div": pl.DataFrame(
                {
                    "ts_code": [_ETF] * 2,
                    "ann_date": ["20250912"] * 2,
                    "imp_anndate": ["20250912"] * 2,
                    "div_proc": ["实施"] * 2,
                    "record_date": ["20250916"] * 2,
                    "ex_date": ["20250917"] * 2,
                    "pay_date": ["20250919"] * 2,
                    "div_cash": [0.012] * 2,
                    # 空值行排在前面：确定性去重不得被到达序欺骗
                    "net_ex_date": [None, "20250917"],
                    "base_unit": [None, 30878.6075],
                }
            ),
        },
    )
    frame = ETFTushareAdapter(_client=client).fetch_etf_dividend(
        source_ticker=_ETF, start_date="2025-01-01", end_date="2025-12-31"
    )
    assert frame.height == 1
    row = frame.row(0, named=True)
    assert row["net_ex_date"] == date(2025, 9, 17)
    assert row["base_unit"] == 30878.6075


@pytest.mark.pit
def test_fund_dividend_empty_response_keeps_numeric_schema(mocker):
    """空公告载荷的数值列必须是 Float64，否则下游 is_finite 校验崩成非 ValueError。"""
    client = _client_mock(
        mocker,
        {"etf_basic": _etf_basic_response(), "fund_div": pl.DataFrame()},
    )
    frame = ETFTushareAdapter(_client=client).fetch_etf_dividend(
        source_ticker=_ETF, start_date="2014-01-01", end_date="2026-01-01"
    )
    assert frame.is_empty()
    assert frame.schema["stock_dividend_ratio"] == pl.Float64
    assert frame.schema["taxable_share_income"] == pl.Float64
    assert frame.schema["knowledge_date"] == pl.Date


class TestFundDailyUniverseIntersection:
    """fund_daily 按日拉取与 etf_basic universe 交集（#513）."""

    def test_by_date_drops_non_etf_rows(self, mocker) -> None:
        client = _client_mock(
            mocker,
            {
                "etf_basic": _etf_basic_response(),
                "fund_daily": _fund_daily_response(),
            },
        )
        adapter = ETFTushareAdapter(_client=client)

        result = adapter.fetch_etf_daily(trade_date="2024-03-29")

        assert result["source_ticker"].to_list() == [_ETF, _ETF_2]
        assert _LOF not in result["source_ticker"].to_list()

    def test_market_quotes_reject_unclassified_exchange_codes(self, mocker) -> None:
        daily = _fund_daily_response()

        def query(**kwargs):
            if kwargs["api_name"] == "fund_daily":
                return daily
            return _etf_basic_response().head(1)

        client = mocker.Mock()
        client.query.side_effect = query

        with pytest.raises(SourceFetchError, match=r"159915[.]SZ"):
            ETFTushareAdapter(_client=client).fetch_etf_daily(trade_date="2024-03-29")

    @pytest.mark.parametrize(
        ("day", "ticker", "excluded"),
        [
            ("2020-12-31", "150012.SZ", True),
            ("2021-01-05", "150012.SZ", False),
            ("2020-12-31", "1500011.SZ", False),
            ("2024-01-02", "161022!1.SZ", True),
            ("2021-01-18", "161022A.SZ", False),
            ("2021-08-16", "161022A.SZ", True),
            ("2024-01-30", "1610221.SZ", True),
            ("2024-01-31", "1610221.SZ", False),
            ("2016-02-24", "1612301.SZ", False),
            ("2017-12-19", "1612301.SZ", True),
            ("2018-09-18", "1612301.SZ", False),
            ("2018-12-20", "5010021.SH", True),
            ("2018-12-24", "5020001.SH", True),
            ("2018-12-24", "5020201.SH", True),
            ("2018-12-26", "5020561.SH", True),
            ("2018-12-25", "5020561.SH", False),
            ("2024-01-02", "501049!1.SH", True),
            ("2024-01-02", "159915!1.SZ", False),
            ("2025-07-07", "184801.SZ", True),
            ("2025-07-08", "184801.SZ", False),
            ("2017-03-17", "184721.SZ", True),
            ("2017-03-20", "184721.SZ", False),
            ("2017-07-04", "184722.SZ", True),
            ("2017-07-05", "184722.SZ", False),
            ("2017-01-03", "184728.SZ", True),
            ("2017-01-04", "184728.SZ", False),
            ("2016-09-23", "1648141.SZ", True),
            ("2016-09-26", "1648141.SZ", False),
            ("2011-07-24", "1601231.SZ", False),
            ("2014-01-02", "1601231.SZ", True),
            ("2016-08-16", "1601231.SZ", True),
            ("2016-08-17", "1601231.SZ", False),
            ("2014-01-02", "1618111.SZ", True),
            ("2014-01-07", "1618111.SZ", False),
            ("2015-05-06", "1642051.SZ", True),
            ("2015-05-07", "1642051.SZ", False),
            ("2014-01-02", "184690.SZ", True),
            ("2014-01-02", "184691.SZ", True),
            ("2014-01-02", "184692.SZ", True),
            ("2014-01-02", "184693.SZ", True),
            ("2014-01-02", "184698.SZ", True),
            ("2014-01-02", "184699.SZ", True),
            ("2014-12-25", "184701.SZ", True),
            ("2014-12-26", "184701.SZ", False),
        ],
    )
    def test_classifies_historical_non_etf_quotes(self, mocker, day, ticker, excluded):
        quotes = pl.concat(
            [
                _fund_daily_response(),
                _fund_daily_response()
                .head(1)
                .with_columns(pl.lit(ticker).alias("ts_code")),
            ]
        ).with_columns(pl.lit(day.replace("-", "")).alias("trade_date"))
        adapter = ETFTushareAdapter(
            _client=_client_mock(
                mocker, {"etf_basic": _etf_basic_response(), "fund_daily": quotes}
            )
        )
        if excluded:
            result = adapter.fetch_etf_daily(trade_date=day)
            assert result["source_ticker"].to_list() == [_ETF, _ETF_2]
        else:
            with pytest.raises(SourceFetchError, match=escape(ticker)):
                adapter.fetch_etf_daily(trade_date=day)

    @pytest.mark.parametrize(
        "exchange_quote",
        [
            "missing",
            "identical",
            "different",
            "conflicting_reference",
            "conflicting_exchange_reference",
            "unknown_venue",
            "future_listing",
        ],
    )
    def test_reported_etf_with_off_exchange_code_requires_matching_exchange_quote(
        self, mocker, exchange_quote: str
    ) -> None:
        alias = "159915.XX" if exchange_quote == "unknown_venue" else "159915.OF"
        basic = _etf_basic_response()
        if exchange_quote == "future_listing":
            basic = basic.with_columns(
                pl.when(pl.col("ts_code") == _ETF_2)
                .then(pl.lit("20240401"))
                .otherwise(pl.col("list_date"))
                .alias("list_date")
            )
        # The provider evidence identifies both spellings as the same ETF.
        alias_reference = basic.filter(pl.col("ts_code") == _ETF_2).with_columns(
            pl.lit(alias).alias("ts_code")
        )
        if exchange_quote == "conflicting_exchange_reference":
            other_listing = basic.filter(pl.col("ts_code") == _ETF_2).with_columns(
                pl.lit("Other ETF").alias("csname")
            )
            basic = pl.concat([basic, other_listing])
        daily = _fund_daily_response()
        if exchange_quote == "unknown_venue":
            outside_quote = daily.head(1).with_columns(
                pl.lit("027944.OF").alias("ts_code")
            )
            daily = pl.concat([daily, outside_quote])
        alias_quote = daily.filter(pl.col("ts_code") == _ETF_2).with_columns(
            pl.lit(alias).alias("ts_code")
        )
        if exchange_quote == "missing":
            daily = daily.filter(pl.col("ts_code") != _ETF_2)
        elif exchange_quote == "different":
            alias_quote = alias_quote.with_columns(pl.lit(2.03).alias("close"))
        if exchange_quote == "conflicting_reference":
            alias_reference = pl.concat(
                [
                    alias_reference,
                    alias_reference.with_columns(pl.lit("Other ETF").alias("csname")),
                ]
            )
        client = _client_mock(
            mocker,
            {
                "etf_basic": pl.concat([basic, alias_reference]),
                "fund_daily": pl.concat([daily, alias_quote]),
            },
        )
        adapter = ETFTushareAdapter(_client=client)

        if exchange_quote == "identical":
            result = adapter.fetch_etf_daily(trade_date="2024-03-29")
            assert result["source_ticker"].to_list() == [_ETF, _ETF_2]
        else:
            with pytest.raises(SourceFetchError, match=escape(alias)):
                adapter.fetch_etf_daily(trade_date="2024-03-29")

    def test_off_exchange_quote_refreshes_the_cached_ticker_scope(self, mocker) -> None:
        basic = _etf_basic_response()
        daily = _fund_daily_response()
        responses = {"etf_basic": basic, "fund_daily": daily}
        client = _client_mock(mocker, responses)
        adapter = ETFTushareAdapter(_client=client)
        assert adapter.fetch_etf_daily(trade_date="2024-03-29").height == 2

        alias = "159915.OF"
        responses["etf_basic"] = pl.concat(
            [
                basic,
                basic.filter(pl.col("ts_code") == _ETF_2).with_columns(
                    pl.lit(alias).alias("ts_code")
                ),
            ]
        )
        responses["fund_daily"] = daily.with_columns(
            pl.when(pl.col("ts_code") == _ETF_2)
            .then(pl.lit(alias))
            .otherwise(pl.col("ts_code"))
            .alias("ts_code")
        )
        with pytest.raises(SourceFetchError, match=r"159915[.]OF"):
            adapter.fetch_etf_daily(trade_date="2024-03-29")

    def test_universe_cached_across_fetches(self, mocker) -> None:
        def fund_daily(**kw):
            # #585 日期守卫：罐头响应的 trade_date 须与请求日一致。
            return _fund_daily_response().with_columns(
                pl.lit(kw["trade_date"]).alias("trade_date")
            )

        client = mocker.Mock()
        client.query.side_effect = lambda **kw: (
            fund_daily(**kw)
            if kw["api_name"] == "fund_daily"
            else _etf_basic_response()
        )
        adapter = ETFTushareAdapter(_client=client)

        adapter.fetch_etf_daily(trade_date="2024-03-29")
        adapter.fetch_etf_daily(trade_date="2024-04-01")

        etf_basic_calls = [
            c
            for c in client.query.call_args_list
            if c.kwargs["api_name"] == "etf_basic"
        ]
        assert len(etf_basic_calls) == 1

    def test_by_date_all_non_etf_returns_empty(self, mocker) -> None:
        client = _client_mock(
            mocker,
            {
                "etf_basic": _etf_basic_response(),
                "fund_daily": _fund_daily_response().filter(pl.col("ts_code") == _LOF),
            },
        )
        adapter = ETFTushareAdapter(_client=client)

        result = adapter.fetch_etf_daily(trade_date="2024-03-29")

        assert result.is_empty()

    def test_empty_universe_fails_closed(self, mocker) -> None:
        client = _client_mock(
            mocker,
            {
                "etf_basic": _etf_basic_response().clear(),
                "fund_daily": _fund_daily_response(),
            },
        )
        adapter = ETFTushareAdapter(_client=client)

        with pytest.raises(SourceFetchError, match="etf_basic"):
            adapter.fetch_etf_daily(trade_date="2024-03-29")


class TestTickerModeUniverseGuard:
    """按标的模式拒绝非 ETF 品种（#513）."""

    def test_fund_daily_ticker_rejects_lof(self, mocker) -> None:
        client = _client_mock(mocker, {"etf_basic": _etf_basic_response()})
        adapter = ETFTushareAdapter(_client=client)

        with pytest.raises(ValueError, match="not in the etf_basic universe"):
            adapter.fetch_etf_daily(
                source_ticker=_LOF,
                start_date="2024-01-01",
                end_date="2024-03-29",
            )

    def test_fund_daily_ticker_accepts_etf(self, mocker) -> None:
        client = _client_mock(
            mocker,
            {
                "etf_basic": _etf_basic_response(),
                "fund_daily": _fund_daily_response().filter(pl.col("ts_code") == _ETF),
            },
        )
        adapter = ETFTushareAdapter(_client=client)

        result = adapter.fetch_etf_daily(
            source_ticker=_ETF,
            start_date="2024-01-01",
            end_date="2024-03-29",
        )

        assert result["source_ticker"].unique().to_list() == [_ETF]

    def test_fund_adj_ticker_rejects_lof(self, mocker) -> None:
        client = _client_mock(mocker, {"etf_basic": _etf_basic_response()})
        adapter = ETFTushareAdapter(_client=client)

        with pytest.raises(ValueError, match="not in the etf_basic universe"):
            adapter.fetch_fund_adj(
                source_ticker=_LOF,
                start_date="2024-01-01",
                end_date="2024-03-29",
            )


class TestFundAdjUniverseIntersection:
    """fund_adj 按日拉取同样与 universe 交集（同根修复）."""

    def test_by_date_drops_non_etf_rows(self, mocker) -> None:
        client = _client_mock(
            mocker,
            {
                "etf_basic": _etf_basic_response(),
                "fund_adj": pl.DataFrame(
                    {
                        "ts_code": [_ETF, _LOF],
                        "trade_date": ["20240329", "20240329"],
                        "adj_factor": [1.0, 3.5],
                    }
                ),
            },
        )
        adapter = ETFTushareAdapter(_client=client)

        result = adapter.fetch_fund_adj(trade_date="2024-03-29")

        assert result["source_ticker"].to_list() == [_ETF]


class TestFundNavUniverseIntersection:
    """fund_nav 全市场滚动窗拉取同样与 universe 交集（同根修复）."""

    @pytest.mark.parametrize("cumulative", [4.2, None])
    def test_window_drops_non_etf_rows(self, mocker, cumulative: float | None) -> None:
        # #585 日期守卫：滚动窗逐日查询的响应行落在请求 nav_date。
        def fund_nav(**kw):
            day = kw["nav_date"]
            return pl.DataFrame(
                {
                    "ts_code": [_ETF, _LOF],
                    "ann_date": ["20240401", "20240401"],
                    "nav_date": [day, day],
                    "unit_nav": [4.05, 1.05],
                    "accum_nav": [cumulative, 1.1],
                }
            )

        client = mocker.Mock()
        client.query.side_effect = lambda **kw: (
            fund_nav(**kw) if kw["api_name"] == "fund_nav" else _etf_basic_response()
        )
        adapter = ETFTushareAdapter(_client=client)

        result = adapter.fetch_fund_nav(trade_date="2024-04-01")

        assert result["source_ticker"].unique().to_list() == [_ETF]
        assert result["acc_nav"].dtype == pl.Float64
        assert result["acc_nav"].unique().to_list() == [cumulative]
        nav_calls = [
            call
            for call in client.query.call_args_list
            if call.kwargs["api_name"] == "fund_nav"
        ]
        assert nav_calls
        assert all(
            call.kwargs["fields"] == "ts_code,ann_date,nav_date,unit_nav,accum_nav"
            for call in nav_calls
        )

    def test_ticker_mode_rejects_lof(self, mocker) -> None:
        client = _client_mock(mocker, {"etf_basic": _etf_basic_response()})
        adapter = ETFTushareAdapter(_client=client)

        with pytest.raises(ValueError, match="not in the etf_basic universe"):
            adapter.fetch_fund_nav(
                source_ticker=_LOF,
                start_date="2024-01-01",
                end_date="2024-03-29",
            )


@pytest.mark.unit
class TestFundShareAdapter:
    """日份额保留业务日、实际观察日和规范单位。"""

    @pytest.mark.pit
    def test_fetch_fund_share_market_wide_day(self, time_machine) -> None:
        time_machine.move_to("2026-10-03T10:45:00+08:00", tick=False)
        client = MagicMock()
        client.query.return_value = pl.DataFrame(
            {
                "ts_code": ["159919.SZ", "510300.SH"],
                "trade_date": ["20260930", "20260930"],
                "total_share": [7040.75, 2411958.77],
                "exchange": ["SZSE", "SSE"],
            }
        )
        adapter = ETFTushareAdapter(_client=client)

        frame = adapter.fetch_fund_share(trade_date="2026-09-30")

        kwargs = client.query.call_args.kwargs
        assert kwargs["api_name"] == "etf_share_size"
        assert kwargs["fields"] == "ts_code,trade_date,total_share,exchange"
        assert kwargs["trade_date"] == "20260930"
        assert frame.columns == [
            "source_ticker",
            "trade_date",
            "knowledge_date",
            "fd_share",
            "fund_type",
            "exchange",
        ]
        rows = {r["source_ticker"]: r for r in frame.to_dicts()}
        assert rows["510300.SH"]["fd_share"] == pytest.approx(2411958.77)
        assert rows["510300.SH"]["exchange"] == "SH"
        assert rows["159919.SZ"]["exchange"] == "SZ"
        assert rows["510300.SH"]["fund_type"] == "ETF"
        assert rows["510300.SH"]["trade_date"] == date(2026, 9, 30)
        assert rows["510300.SH"]["knowledge_date"] == date(2026, 10, 3)

    @pytest.mark.parametrize(
        ("response_date", "exchange", "message"),
        [
            ("20261118", "SZSE", "requested trade date"),
            ("20261119", "SSE", "exchange"),
        ],
    )
    def test_market_share_rejects_wrong_session_or_exchange(
        self, response_date, exchange, message
    ) -> None:
        client = MagicMock()
        client.query.return_value = pl.DataFrame(
            {
                "ts_code": ["159915.SZ"],
                "trade_date": [response_date],
                "total_share": [1.0],
                "exchange": [exchange],
            }
        )
        with pytest.raises(SourceFetchError, match=message):
            ETFTushareAdapter(_client=client).fetch_fund_share(trade_date="2026-11-19")

    def test_market_share_retries_reit_only_and_preserves_unknown_codes(self) -> None:
        client = MagicMock()
        adapter = ETFTushareAdapter(_client=client)
        rows = pl.DataFrame(
            {
                "ts_code": [
                    "180101.SZ",
                    "181001.SZ",
                    "159915.SZ",
                    "199999.SZ",
                    "920001.BJ",
                ],
                "trade_date": ["20261119"] * 5,
                "total_share": [1.0, 2.0, 3.0, 4.0, 5.0],
                "exchange": ["SZSE"] * 4 + ["BSE"],
            }
        )
        client.query.side_effect = [rows.head(2), rows]
        with pytest.raises(SourceFetchError, match="ETF coverage pending"):
            adapter.fetch_fund_share(trade_date="2026-11-19")
        next_observation = adapter.fetch_fund_share(trade_date="2026-11-19")
        assert next_observation["source_ticker"].to_list() == ["159915.SZ", "199999.SZ"]


@pytest.mark.parametrize("bad", ["ticker", "announcement", "implementation", "daily"])
def test_fund_dividend_refuses_ambiguous_identity_publication_and_daily_coverage(
    mocker, bad
):
    response = pl.DataFrame(
        {
            "ts_code": [_ETF if bad != "ticker" else _LOF],
            "ann_date": ["20140115" if bad != "announcement" else None],
            "imp_anndate": ["20140115" if bad != "implementation" else None],
            "div_proc": ["实施"],
            "record_date": ["20140120"],
            "ex_date": ["20140121"],
            "pay_date": ["20140127"],
            "div_cash": [0.048],
        }
    )
    adapter = ETFTushareAdapter(
        _client=_client_mock(
            mocker,
            {
                "etf_basic": _etf_basic_response(),
                "fund_div": response,
            },
        )
    )
    if bad == "daily":
        with pytest.raises(ValueError, match="require ticker"):
            adapter.fetch_etf_dividend(trade_date="2014-01-15")
    else:
        with pytest.raises(SourceFetchError, match="Failed to fetch etf_dividend"):
            adapter.fetch_etf_dividend(
                source_ticker=_ETF, start_date="2014-01-01", end_date="2014-01-31"
            )


@pytest.mark.pit
def test_fund_dividend_valued_pair_dedup_is_order_independent(mocker):
    """对抗轴 F3（票 local-022）：双有值修订对去重不依赖到达序."""
    rows = {
        "ts_code": [_ETF] * 2,
        "ann_date": ["20250912"] * 2,
        "imp_anndate": ["20250912"] * 2,
        "div_proc": ["实施"] * 2,
        "record_date": ["20250916"] * 2,
        "ex_date": ["20250917"] * 2,
        "pay_date": ["20250919"] * 2,
        "div_cash": [0.012] * 2,
        "net_ex_date": ["20250918", "20250917"],
        "base_unit": [None, None],
    }

    def build(mocker, frame):
        client = _client_mock(
            mocker, {"etf_basic": _etf_basic_response(), "fund_div": frame}
        )
        return ETFTushareAdapter(_client=client).fetch_etf_dividend(
            source_ticker=_ETF, start_date="2025-01-01", end_date="2025-12-31"
        )

    forward = build(mocker, pl.DataFrame(rows))
    reversed_rows = {k: list(reversed(v)) for k, v in rows.items()}
    backward = build(mocker, pl.DataFrame(reversed_rows))

    assert forward.equals(backward)
    assert forward.height == 1
    # 双有值平局取更晚净值除权日（值排序降序），与到达序无关。
    assert forward.row(0, named=True)["net_ex_date"] == date(2025, 9, 18)
