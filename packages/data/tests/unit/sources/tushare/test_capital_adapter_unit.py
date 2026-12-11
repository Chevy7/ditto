"""Tests for CapitalTushareAdapter."""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import polars as pl
import pytest
import pytest_mock
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.config import DataSourceSettings
from ditto_data.sources.base import PaginationCorruptionError
from ditto_data.sources.tushare._announcement_range import fetch_corporate_actions_range
from ditto_data.sources.tushare.adapters.capital import CapitalTushareAdapter
from ditto_data.sources.tushare.adapters.fundamental import FundamentalTushareAdapter
from ditto_data.sources.tushare.client import TushareClient, retain_tushare_row_identity
from ditto_data.sources.tushare.processors.mappings.capital import (
    normalize_valuation_metrics_for_lake,
)


class TestCapitalTushareAdapterFetchValuationMetrics:
    """Tests for fetch_valuation_metrics method."""

    def test_fetch_valuation_metrics_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test fetching valuation metrics returns valid DataFrame."""
        # Arrange - Mock Tushare API response (using actual API field names)
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "trade_date": ["20240101"],
                "pe": [10.5],
                "pb": [1.2],
                "ps": [2.3],
                "dv_ratio": [0.03],  # API returns dv_ratio, not dividend_yield
                "total_mv": [1000000000.0],
                "free_share": [123.4567],
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_valuation_metrics(ts_code="000001.SZ")

        # Assert
        assert len(result) > 0
        assert "source_ticker" in result.columns
        assert "trade_date" in result.columns
        assert "pe_ratio" in result.columns
        assert "pb_ratio" in result.columns
        assert result["source_ticker"][0] == "000001.SZ"
        assert "free_share" in mock_client.query.call_args.kwargs["fields"].split(",")
        assert result["free_float_shares"][0] == pytest.approx(123.4567)
        assert result["knowledge_date"][0] == date(2024, 1, 2)
        assert (
            result["effective_from"][0]
            == datetime.now(ZoneInfo("Asia/Shanghai")).date()
        )

    def test_fetch_valuation_metrics_empty_response_returns_empty_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """
        Test fetching valuation metrics with empty response returns empty
        DataFrame.
        """
        # Arrange
        mock_response = pl.DataFrame()

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_valuation_metrics(ts_code="000001.SZ")

        # Assert
        assert len(result) == 0
        assert "source_ticker" in result.columns

    def test_fetch_valuation_metrics_preserves_legacy_units_and_normalizes_for_lake(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Legacy SQLite keeps 万元/万股/%; Lake helper converts to SI/decimal."""
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "trade_date": ["20260605"],
                "pe": [8.5],
                "pe_ttm": [8.1],
                "pb": [0.75],
                "ps": [1.4],
                "ps_ttm": [1.35],
                "dv_ratio": [4.5],  # %
                "dv_ttm": [4.8],  # %
                "total_mv": [20_000_000.0],  # 万元
                "circ_mv": [18_000_000.0],  # 万元
                "turnover_rate_f": [2.25],  # %
                "volume_ratio": [1.35],
                "free_share": [1_500_000.0],  # 万股
            }
        )
        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_valuation_metrics(trade_date="20260605")

        requested = set(mock_client.query.call_args.kwargs["fields"].split(","))
        assert {
            "pe_ttm",
            "ps_ttm",
            "dv_ttm",
            "circ_mv",
            "turnover_rate_f",
            "volume_ratio",
        }.issubset(requested)
        # Legacy SQLite parity: units remain unchanged (万元/万股/%)
        assert result["pe_ttm"][0] == pytest.approx(8.1)
        assert result["ps_ttm"][0] == pytest.approx(1.35)
        assert result["dividend_yield"][0] == pytest.approx(4.5)
        assert result["dv_ttm"][0] == pytest.approx(4.8)
        assert result["market_cap"][0] == pytest.approx(20_000_000.0)
        assert result["circ_mv"][0] == pytest.approx(18_000_000.0)
        assert result["turnover_rate_f"][0] == pytest.approx(2.25)
        assert result["volume_ratio"][0] == pytest.approx(1.35)
        assert result["free_float_shares"][0] == pytest.approx(1_500_000.0)

        # Tier 1 Parquet Lake helper converts 万元->元, 万股->股, %->decimal
        lake_df = normalize_valuation_metrics_for_lake(result)
        assert lake_df["dividend_yield"][0] == pytest.approx(0.045)
        assert lake_df["dv_ttm"][0] == pytest.approx(0.048)
        assert lake_df["market_cap"][0] == pytest.approx(2.0e11)
        assert lake_df["circ_mv"][0] == pytest.approx(1.8e11)
        assert lake_df["turnover_rate_f"][0] == pytest.approx(0.0225)
        assert lake_df["free_float_shares"][0] == pytest.approx(1.5e10)
        assert lake_df["volume_ratio"][0] == pytest.approx(1.35)


class TestCapitalTushareAdapterFetchDividend:
    """Tests for fetch_dividend method."""

    def test_fetch_dividend_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test fetching dividend data returns valid DataFrame."""
        # Arrange - Mock Tushare API response (using actual API field names)
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ex_date": ["20240101"],
                "cash_div": [0.5],  # API returns cash_div
                "cash_div_tax": [0.5],
                "pay_date": ["20240105"],
                "imp_ann_date": ["20231228"],
                "end_date": ["20231231"],
                "stk_div": [0.0],
                "stk_bo_rate": [0.0],
                "stk_co_rate": [0.0],
                "div_listdate": [None],
                "record_date": ["20240102"],
                "ann_date": ["20240101"],
                "div_proc": ["实施"],  # P015: 实施进度
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_dividend(ts_code="000001.SZ")

        # Assert
        assert len(result) > 0
        assert "source_ticker" in result.columns
        assert "ex_dividend_date" in result.columns
        assert "dividend_per_share" in result.columns
        assert "div_proc" in result.columns  # P015: 验证实施进度字段


class TestCapitalTushareAdapterFetchMarginTrading:
    """Tests for fetch_margin_trading method."""

    def test_fetch_margin_trading_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test fetching margin trading data returns valid DataFrame."""
        # Arrange - Mock Tushare API response (using actual API field names)
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "trade_date": ["20240101"],
                "rzye": [100000.0],  # 融资余额
                "rzmre": [1000.0],  # 融资买入量
                "rqye": [50000.0],  # 融券余额
                "rqmcl": [500.0],  # 融券卖出量
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_margin_trading(ts_code="000001.SZ")

        # Assert
        assert len(result) > 0
        assert "source_ticker" in result.columns
        assert "margin_buy_balance" in result.columns
        assert "short_sell_balance" in result.columns


class TestCapitalTushareAdapterFetchPledgeRatio:
    """Tests for fetch_pledge_ratio method."""

    def test_fetch_pledge_ratio_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test fetching pledge ratio data returns valid DataFrame."""
        # Arrange - Mock Tushare API response (using actual API field names)
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "end_date": ["20240101"],  # Required for date conversion
                "pledge_ratio": [5.5],
                "total_share": [10000000.0],
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_pledge_ratio(ts_code="000001.SZ")

        # Assert
        assert len(result) > 0
        assert "source_ticker" in result.columns
        assert "pledge_ratio" in result.columns
        assert "total_shares" in result.columns

    def test_fetch_pledge_ratio_forwards_report_date_as_end_date(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """report_date must reach the API as end_date (#512).

        此前 report_date 被静默丢弃，「按期拉取」退化为全表翻页且被
        单次 1000 行上限静默截断。
        """
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ", "000002.SZ"],
                "end_date": ["20240329", "20240329"],
                "pledge_ratio": [5.5, 1.2],
                "total_share": [10000000.0, 20000000.0],
            }
        )
        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        adapter = CapitalTushareAdapter(_client=mock_client)
        adapter.fetch_pledge_ratio(report_date="20240329")

        call_kwargs = mock_client.query.call_args.kwargs
        assert call_kwargs["api_name"] == "pledge_stat"
        assert call_kwargs["end_date"] == "20240329"

    def test_fetch_pledge_ratio_without_report_date_keeps_full_pull(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """按标的回填模式（无日期过滤）保持全历史语义，不受本修复影响."""
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "end_date": ["20240329"],
                "pledge_ratio": [5.5],
                "total_share": [10000000.0],
            }
        )
        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        adapter = CapitalTushareAdapter(_client=mock_client)
        adapter.fetch_pledge_ratio(ts_code="000001.SZ")

        call_kwargs = mock_client.query.call_args.kwargs
        assert "end_date" not in call_kwargs
        assert call_kwargs["ts_code"] == "000001.SZ"


class TestCapitalTushareAdapterFetchIndexComposition:
    """Tests for fetch_index_composition method."""

    def test_fetch_index_composition_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Latest composition keeps only current members (is_new boundary)."""
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ", "600000.SH"],
                "in_date": ["20200101", "20200101"],
                "out_date": ["", "20240614"],
                "is_new": [1, 0],
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_index_composition(index_code="000001.SH")

        assert result["source_ticker"].to_list() == ["000001.SZ"]
        assert "index_id" in result.columns
        assert "effective_from" in result.columns

    def test_fetch_index_composition_asof_keeps_removed_members_in_window(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Historical asof keeps old members inside their in/out window."""
        mock_response = pl.DataFrame(
            {
                "ts_code": [
                    "000001.SZ",
                    "600000.SH",
                    "000002.SZ",
                    "600036.SH",
                ],
                "in_date": ["20200101", "20200101", "20240617", "20200101"],
                "out_date": ["", "20240620", "", "20240601"],
                "is_new": [1, 0, 1, 0],
            }
        )
        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_index_composition("000300.SH", asof_date="2024-06-16")

        assert sorted(result["source_ticker"].to_list()) == ["000001.SZ", "600000.SH"]
        mock_client.query.assert_called_once_with(
            api_name="index_member",
            index_code="000300.SH",
            fields="ts_code,in_date,out_date,is_new",
        )

    def test_fetch_index_composition_with_weight_joins_on_source_ticker(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """with_weight uses the same ticker key as fetch_index_weight."""
        mock_client = mocker.Mock()
        mock_client.query.side_effect = [
            pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "600000.SH"],
                    "in_date": ["20200101", "20200101"],
                    "out_date": ["", ""],
                    "is_new": [1, 1],
                }
            ),
            pl.DataFrame(
                {
                    "index_code": ["000001.SZ", "600000.SH"],
                    "con_code": ["000001.SZ", "600000.SH"],
                    "trade_date": ["20241227", "20241227"],
                    "weight": [60.0, 40.0],
                }
            ),
        ]

        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_index_composition("000300.SH", with_weight=True)

        assert sorted(result["weight"].to_list()) == [40.0, 60.0]

    def test_fetch_index_weight_returns_observation_fact_rows(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Weights stay monthly observation facts; no fabricated effective dates."""
        mock_client = mocker.Mock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "con_code": ["600000.SH", "600036.SH"],
                "trade_date": ["20241227", "20241227"],
                "weight": [60.0, 40.0],
            }
        )
        adapter = CapitalTushareAdapter(_client=mock_client)

        result = adapter.fetch_index_weight("000300.SH", "20241227")

        assert result.columns == [
            "index_code",
            "source_ticker",
            "trade_date",
            "weight",
        ]
        assert result["trade_date"].dtype == pl.Date
        assert result["trade_date"].to_list() == [
            date(2024, 12, 27),
            date(2024, 12, 27),
        ]
        assert "effective_from" not in result.columns
        assert "effective_to" not in result.columns

    def test_fetch_index_weight_supports_provider_date_range(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        mock_client = mocker.Mock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "con_code": ["600000.SH"],
                "trade_date": ["20241227"],
                "weight": [100.0],
            }
        )
        adapter = CapitalTushareAdapter(_client=mock_client)

        adapter.fetch_index_weight(
            "000300.SH",
            start_date="20240101",
            end_date="20241231",
        )

        mock_client.query.assert_called_once_with(
            api_name="index_weight",
            index_code="000300.SH",
            start_date="20240101",
            end_date="20241231",
            fields="index_code,con_code,trade_date,weight",
        )


class TestCapitalTushareAdapterFetchCorporateActions:
    """Tests for fetch_corporate_actions method."""

    def test_fetch_corporate_actions_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Normalize official repurchase and share-float endpoints together."""
        repurchase = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20240101"],
                "end_date": ["20240115"],
                "proc": ["完成"],
                "exp_date": [None],
                "vol": [1_000_000.0],
                "amount": [10_000_000.0],
            }
        )
        share_float = pl.DataFrame(
            {
                "ts_code": ["000002.SZ"],
                "ann_date": ["20240102"],
                "float_date": ["20240120"],
                "float_share": [2_000_000.0],
                "float_ratio": [1.5],
                "holder_name": ["holder"],
                "share_type": ["首发原股东限售股份"],
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.side_effect = [repurchase, share_float]

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_corporate_actions(
            start_date="20240101",
            end_date="20240331",
        )

        assert result["source_ticker"].to_list() == ["000001.SZ", "000002.SZ"]
        assert result["action_type"].to_list() == [
            "share_repurchase",
            "restricted_share_release",
        ]
        assert result["action_date"].to_list() == [
            date(2024, 1, 15),
            date(2024, 1, 20),
        ]
        assert result["knowledge_date"].to_list() == [
            date(2024, 1, 1),
            date(2024, 1, 2),
        ]
        assert result["effective_from"].to_list() == [
            date(2024, 1, 1),
            date(2024, 1, 2),
        ]
        assert result["effective_to"].to_list() == [None, None]
        assert result.columns == [
            "source_ticker",
            "action_type",
            "action_date",
            "knowledge_date",
            "effective_from",
            "effective_to",
            "description",
            "source_observation_id",
            "source_available_on",
            "observation_ordinal",
        ]
        api_names = [
            call.kwargs["api_name"] for call in mock_client.query.call_args_list
        ]
        assert api_names == [
            "repurchase",
            "share_float",
        ]

    def test_fetch_corporate_actions_fills_missing_provider_dates_without_lookahead(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Required event dates fall back only to dates observable on the row."""
        repurchase = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20240101"],
                "end_date": [None],
                "proc": ["预案"],
                "exp_date": ["20240630"],
                "vol": [None],
                "amount": [None],
            }
        )
        share_float = pl.DataFrame(
            {
                "ts_code": ["000002.SZ"],
                "ann_date": [None],
                "float_date": ["20240120"],
                "float_share": [2_000_000.0],
                "float_ratio": [1.5],
                "holder_name": ["holder"],
                "share_type": ["股权分置限售股份"],
            }
        )
        mock_client = mocker.Mock()
        mock_client.query.side_effect = [repurchase, share_float]

        result = CapitalTushareAdapter(_client=mock_client).fetch_corporate_actions(
            start_date="20240101",
            end_date="20240331",
        )

        assert result["action_date"].to_list() == [
            date(2024, 1, 1),
            date(2024, 1, 20),
        ]
        assert result["knowledge_date"].to_list() == [
            date(2024, 1, 1),
            date(2024, 1, 20),
        ]
        assert result["effective_from"].to_list() == [
            date(2024, 1, 1),
            date(2024, 1, 20),
        ]
        assert result["effective_to"].to_list() == [None, None]

    def test_fetch_corporate_actions_exact_announcement_date_uses_documented_filter(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Both constituent APIs are bounded by the same exact knowledge date."""
        mock_client = mocker.Mock()
        mock_client.query.side_effect = [pl.DataFrame(), pl.DataFrame()]

        CapitalTushareAdapter(_client=mock_client).fetch_corporate_actions(
            ann_date="20240102"
        )

        assert [item.kwargs for item in mock_client.query.call_args_list] == [
            {
                "api_name": "repurchase",
                "fields": "ts_code,ann_date,end_date,proc,exp_date,vol,amount",
                "ann_date": "20240102",
            },
            {
                "api_name": "share_float",
                "fields": (
                    "ts_code,ann_date,float_date,float_share,float_ratio,"
                    "holder_name,share_type"
                ),
                "ann_date": "20240102",
            },
        ]


class TestCapitalTushareAdapterFetchShareBuyback:
    """Tests for fetch_share_buyback method."""

    def test_fetch_share_buyback_returns_dataframe(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test fetching share buyback data returns valid DataFrame."""
        # Arrange - Mock Tushare share_float API response
        mock_response = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20240101"],
                "float_date": ["20240115"],
                "float_share": [50000000.0],
                "float_ratio": [2.5],
                "holder_name": ["某持有人"],
                "share_type": ["首发原始股"],
            }
        )

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_share_buyback(ts_code="000001.SZ")

        # Assert
        assert len(result) > 0
        assert "source_ticker" in result.columns
        assert "announcement_date" in result.columns
        assert "effective_date" in result.columns
        assert "float_shares" in result.columns
        assert "float_ratio" in result.columns
        assert "holder_name" in result.columns
        assert "share_type" in result.columns

    def test_fetch_share_buyback_multi_holder_rows_stay_distinct(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """同 float_date 多持有人行不塌缩（票 local-023 实测形态 002933.SZ）.

        余江/兰灿红同解禁日同股数同比例，仅 holder_name 不同——五列投影
        下这两行完全相同，七列下必须保持两行独立。
        """
        mock_response = pl.DataFrame(
            {
                "ts_code": ["002933.SZ"] * 2,
                "ann_date": ["20210825"] * 2,
                "float_date": ["20210830"] * 2,
                "float_share": [61324.0, 61324.0],
                "float_ratio": [0.0523, 0.0523],
                "holder_name": ["余江", "兰灿红"],
                "share_type": ["首发原始股"] * 2,
            }
        )
        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_share_buyback(ts_code="002933.SZ")

        assert result.height == 2
        assert set(result["holder_name"].to_list()) == {"余江", "兰灿红"}
        # 修订对（仅 ann_date 分歧，#1130）同样保持独立行，不做折叠。
        revised = pl.DataFrame(
            {
                "ts_code": ["002933.SZ"] * 2,
                "ann_date": ["20180827", "20190827"],
                "float_date": ["20190828"] * 2,
                "float_share": [7700000.0, 7700000.0],
                "float_ratio": [6.5616, 6.5616],
                "holder_name": ["北京科桥嘉永创业投资中心(有限合伙)"] * 2,
                "share_type": ["首发原始股"] * 2,
            }
        )
        mock_client.query.return_value = revised
        result = adapter.fetch_share_buyback(ts_code="002933.SZ")
        assert result.height == 2
        assert set(result["announcement_date"].dt.strftime("%Y%m%d")) == {
            "20180827",
            "20190827",
        }

    def test_fetch_share_buyback_empty_response(
        self,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test fetching share buyback with empty response returns empty DataFrame."""
        # Arrange
        mock_response = pl.DataFrame()

        mock_client = mocker.Mock()
        mock_client.query.return_value = mock_response

        # Act
        adapter = CapitalTushareAdapter(_client=mock_client)
        result = adapter.fetch_share_buyback(ts_code="000001.SZ")

        # Assert
        assert len(result) == 0
        assert "source_ticker" in result.columns


def test_corporate_actions_authentication_failure_on_required_leg_still_blocks(
    respx_mock,
) -> None:
    from ditto_data.errors import SourceAuthenticationError
    from ditto_data.sources.tushare.adapters.capital_corporate import (
        CapitalCorporateTushareAdapter,
    )

    route = respx_mock.post("http://api.tushare.pro").respond(
        200, json={"code": 2002, "msg": "token rejected"}
    )
    with TushareClient(settings=DataSourceSettings(tushare_token="fixture")) as client:
        with pytest.raises(SourceAuthenticationError):
            CapitalCorporateTushareAdapter(_client=client).fetch_corporate_actions(
                ann_date="20261201"
            )
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content)["api_name"] == "repurchase"


@pytest.mark.parametrize("code", ["", "000300.SH,000905.SH"])
def test_index_weight_rejects_market_or_multi_index_request(code, mocker):
    client = mocker.Mock()
    adapter = CapitalTushareAdapter(_client=client)
    with pytest.raises(ValueError, match="single index_code"):
        adapter.fetch_index_weight(code, trade_date="20261105")
    client.query.assert_not_called()


def test_corporate_actions_range_preserves_actual_page_and_row(
    tmp_path, respx_mock, monkeypatch
):
    archive = SourceObservationArchive(tmp_path / "raw")
    monkeypatch.setattr(
        "ditto_data.sources.tushare.client.resolve_page_size", lambda _: 2
    )
    quote = ["600000.SH", "20261119", "20261123", 100.0, 1.0, "甲", "股权激励"]
    releases = [quote, quote, [*quote[:5], "乙", quote[-1]]]
    responses = {
        "repurchase": [["600000.SH", "20261119", "20261118", "完成", None, 3.0, 7.0]],
        "share_float": releases,
    }

    def respond(request: httpx.Request) -> httpx.Response:
        submitted = json.loads(request.content)
        if submitted["api_name"] not in responses:
            return httpx.Response(502, text="Bad Gateway")
        offset, limit = (submitted["params"][value] for value in ("offset", "limit"))
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "fields": submitted["fields"].split(","),
                    "items": responses[submitted["api_name"]][offset : offset + limit],
                },
            },
        )

    route = respx_mock.post("https://tushare.test/").mock(side_effect=respond)
    client = TushareClient(
        DataSourceSettings(http_base_url="https://tushare.test"),
        token="fixture-not-a-token",
        observation_archive=archive,
    )
    try:
        adapter = FundamentalTushareAdapter(_client=client)
        # Both equal rows from the first page and the next page must survive.
        frame = fetch_corporate_actions_range(adapter, "2026-11-19", "2026-11-19")
    finally:
        client.close()

    seen = set()
    for row in frame.iter_rows(named=True):
        page, raw = archive.read(row["source_observation_id"])
        position = row["observation_ordinal"]
        field_names, items = raw["fields"], raw["items"]
        assert isinstance(field_names, list)
        assert isinstance(items, list)
        fields = dict(zip(field_names, items[position - 1], strict=True))
        if row["action_type"] == "share_repurchase":
            assert page["api_name"] == "repurchase"
        else:
            assert page["api_name"] == "share_float"
            assert f"holder={fields['holder_name']}" in row["description"]
        params = page["request_parameters"]
        assert isinstance(params, dict)
        seen.add((page["api_name"], params["offset"], position))
    assert seen == {
        ("repurchase", 0, 1),
        ("share_float", 0, 1),
        ("share_float", 0, 2),
        ("share_float", 2, 1),
    }
    assert {
        json.loads(call.request.content)["api_name"] for call in route.calls
    } == responses.keys()


@pytest.mark.parametrize("provider_cap", [500, 501])
def test_observation_grain_pagination_rejects_ambiguous_equal_rows(
    respx_mock, monkeypatch, provider_cap
):
    monkeypatch.setattr(
        "ditto_data.sources.tushare.client.resolve_page_size", lambda _: 501
    )
    items = [[f"{index:06d}.SH"] for index in range(provider_cap)] + [["000000.SH"]]

    def respond(request: httpx.Request) -> httpx.Response:
        params = json.loads(request.content)["params"]
        start = params["offset"]
        end = start + min(provider_cap, params["limit"])
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "fields": ["ts_code"],
                    "items": items[start:end],
                },
            },
        )

    respx_mock.post("https://tushare.test/").mock(side_effect=respond)
    client = TushareClient(
        DataSourceSettings(http_base_url="https://tushare.test"),
        token="fixture-not-a-token",
    )
    try:
        with retain_tushare_row_identity(), pytest.raises(PaginationCorruptionError):
            client.query("share_float", "ts_code", ann_date="20261119")
    finally:
        client.close()
