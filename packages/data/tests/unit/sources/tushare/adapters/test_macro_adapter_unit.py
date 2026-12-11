"""Tests for MacroTushareAdapter."""

from __future__ import annotations

from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_data.sources.schemas.macro_schemas import MACRO_INDICATOR_SOURCE_SCHEMA


@pytest.mark.unit
class TestMacroTushareAdapterFetchIndicators:
    """Tests for MacroTushareAdapter.fetch_indicators method."""

    def test_fetch_indicators_returns_correct_schema(self) -> None:
        """Return DataFrame with MACRO_INDICATOR_SOURCE_SCHEMA columns."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "month": ["202401"],
                "nt_yoy": [0.7],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CPI_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        expected_columns = set(MACRO_INDICATOR_SOURCE_SCHEMA.schema.keys())
        assert set(result.columns) == expected_columns

    def test_shibor_range_uses_one_bounded_provider_request(self) -> None:
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {"date": ["20240102"], "on": [1.5]}
        )
        adapter = MacroTushareAdapter(_client=mock_client)

        result = adapter.fetch_macro_indicators_range(
            "2024-01-01",
            "2024-12-31",
        )

        assert result.height == 1
        mock_client.query.assert_called_once_with(
            api_name="shibor",
            fields="date,on",
            start_date="20240101",
            end_date="20241231",
        )

    def test_daily_shibor_rejects_rows_from_a_later_date(self) -> None:
        from ditto_data.errors.network import SourceFetchError
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        client = MagicMock()
        client.query.return_value = pl.DataFrame({"date": ["20261125"], "on": [1.5]})
        with pytest.raises(SourceFetchError, match="outside the requested date range"):
            MacroTushareAdapter(_client=client).fetch_macro_indicators("2026-11-23")

    def test_fetch_indicators_uses_correct_api_and_field(self) -> None:
        """Uses correct API name and field from metadata."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "quarter": ["2024Q1"],
                "gdp_yoy": [5.3],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        adapter.fetch_indicators(
            codes=["CN_GDP_YOY"],
            start_date="2024-01-01",
            end_date="2024-03-31",
        )

        mock_client.query.assert_called_once()
        call_kwargs = mock_client.query.call_args.kwargs
        assert call_kwargs["api_name"] == "cn_gdp"
        # fields should include the required field
        assert "gdp_yoy" in call_kwargs["fields"]

    def test_pmi_uses_lowercase_provider_date_and_value_fields(self) -> None:
        """Normalize the actual cn_pmi provider schema."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {"month": ["202401"], "pmi010000": [49.2]}
        )

        result = MacroTushareAdapter(_client=mock_client).fetch_indicators(
            codes=["CN_PMI_MFG"],
            start_date="2024-01-01",
            end_date="2024-01-31",
            observed_on=date(2026, 9, 1),
        )

        assert result.height == 1
        assert result["date"][0] == date(2024, 1, 1)
        assert result["value"][0] == 49.2
        assert "month" in mock_client.query.call_args.kwargs["fields"]
        assert "pmi010000" in mock_client.query.call_args.kwargs["fields"]

    def test_provider_full_history_response_is_bounded_locally(self) -> None:
        """China macro APIs ignore generic start/end parameters."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {"month": ["202312", "202401", "202402"], "nt_yoy": [0.1, 0.2, 0.3]}
        )

        result = MacroTushareAdapter(_client=mock_client).fetch_indicators(
            codes=["CN_CPI_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
            observed_on=date(2026, 9, 1),
        )

        assert result.get_column("date").to_list() == [date(2024, 1, 1)]

    def test_fetch_indicators_unknown_code_skipped(self) -> None:
        """Unknown indicator codes are skipped."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        adapter = MacroTushareAdapter(_client=mock_client)

        result = adapter.fetch_indicators(
            codes=["UNKNOWN_CODE"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        # No API call made
        mock_client.query.assert_not_called()
        # Returns empty DataFrame with correct schema
        assert result.height == 0
        assert set(result.columns) == set(MACRO_INDICATOR_SOURCE_SCHEMA.schema.keys())

    def test_fetch_indicators_empty_response(self) -> None:
        """Empty response returns empty DataFrame with correct schema."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "month": [],
                "nt_yoy": [],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CPI_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        assert result.height == 0
        assert set(result.columns) == set(MACRO_INDICATOR_SOURCE_SCHEMA.schema.keys())

    def test_nonempty_response_missing_requested_field_fails(self) -> None:
        from ditto_data.sources.base import SourceFetchError
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        client = MagicMock()
        client.query.return_value = pl.DataFrame({"month": ["202401"]})
        with pytest.raises(SourceFetchError) as error:
            MacroTushareAdapter(_client=client).fetch_indicators(
                ["CN_PMI_MFG"], "2024-01-01", "2024-01-31"
            )
        assert "missing macro field: pmi010000" in str(error.value.__cause__)

    def test_historical_macro_uses_period_end_plus_empirical_lag(
        self,
    ) -> None:
        """China macro knowledge_date uses period_end + empirical lag."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        def mock_query(**kwargs):  # type: ignore[no-untyped-def]
            api = kwargs.get("api_name")
            if api == "cn_pmi":
                return pl.DataFrame({"month": ["202401"], "pmi010000": [49.2]})
            if api == "cn_cpi":
                return pl.DataFrame({"month": ["202401"], "nt_yoy": [0.7]})
            if api == "cn_m":
                return pl.DataFrame({"month": ["202401"], "m2_yoy": [8.7]})
            if api == "cn_gdp":
                return pl.DataFrame({"quarter": ["2024Q1"], "gdp_yoy": [5.3]})
            return pl.DataFrame()

        mock_client = MagicMock()
        mock_client.query.side_effect = mock_query

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_PMI_MFG", "CN_CPI_YOY", "CN_M2_YOY", "CN_GDP_YOY"],
            start_date="2024-01-01",
            end_date="2024-03-31",
            observed_on=date(2026, 9, 1),  # Must NOT override empirical lag!
        )

        by_code = {
            row["indicator_code"]: row["knowledge_date"] for row in result.to_dicts()
        }
        assert by_code["CN_PMI_MFG"] == date(2024, 2, 1)  # Jan 31 + 1d
        assert by_code["CN_CPI_YOY"] == date(2024, 2, 12)  # Jan 31 + 12d
        assert by_code["CN_M2_YOY"] == date(2024, 2, 15)  # Jan 31 + 15d
        assert by_code["CN_GDP_YOY"] == date(2024, 4, 20)  # Mar 31 + 20d

    def test_historical_daily_macro_uses_same_day_zero_lag(self) -> None:
        """Daily SHIBOR publishes same day (+0d), never stamped with retrieval date."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "date": ["20240115"],
                "on": [1.75],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CREDIT_TS"],
            start_date="2024-01-15",
            end_date="2024-01-15",
            observed_on=date(2026, 9, 1),
        )

        assert result.height == 1
        assert result["date"][0] == date(2024, 1, 15)
        assert result["knowledge_date"][0] == date(2024, 1, 15)

        range_res = adapter.fetch_macro_indicators_range(
            "2024-01-15", "2024-01-15", observed_on=date(2026, 9, 1)
        )
        assert range_res["knowledge_date"][0] == date(2024, 1, 15)

    def test_fetch_multiple_indicators_from_same_api(self) -> None:
        """M0, M1, M2 from same cn_m API use single call."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "month": ["202401"],
                "m0_yoy": [5.0],
                "m1_yoy": [3.0],
                "m2_yoy": [8.0],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_M0_YOY", "CN_M1_YOY", "CN_M2_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        # Should call cn_m API once (not 3 times)
        mock_client.query.assert_called_once()
        # Should return 3 rows (one per indicator)
        assert result.height == 3

    def test_fetch_multiple_indicators_from_different_apis(self) -> None:
        """Indicators from different APIs make multiple calls."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        call_count = 0

        def mock_query(**kwargs):  # type: ignore[no-untyped-def]
            nonlocal call_count
            call_count += 1
            api_name = kwargs.get("api_name")
            if api_name == "cn_cpi":
                return pl.DataFrame({"month": ["202401"], "nt_yoy": [0.7]})
            elif api_name == "cn_ppi":
                return pl.DataFrame({"month": ["202401"], "ppi_yoy": [-2.5]})
            return pl.DataFrame()

        mock_client = MagicMock()
        mock_client.query.side_effect = mock_query

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CPI_YOY", "CN_PPI_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        # Should make 2 API calls
        assert call_count == 2
        assert result.height == 2

    def test_fetch_indicators_includes_metadata_columns(self) -> None:
        """Result includes all metadata columns."""
        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "month": ["202401"],
                "nt_yoy": [0.7],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CPI_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        assert result["indicator_code"][0] == "CN_CPI_YOY"
        assert result["indicator_name"][0] == "CPI同比"
        assert result["category"][0] == "prices"
        assert result["frequency"][0] == "monthly"
        assert result["source"][0] == "tushare"
        assert result["need_pit"][0] is True

    def test_fetch_indicators_parses_monthly_date(self) -> None:
        """Monthly date string (YYYYMM) is parsed correctly."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "month": ["202401"],
                "nt_yoy": [0.7],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CPI_YOY"],
            start_date="2024-01-01",
            end_date="2024-01-31",
        )

        assert result["date"][0] == date(2024, 1, 1)

    def test_fetch_indicators_parses_quarterly_date(self) -> None:
        """Quarterly date string (YYYYQq) is parsed correctly."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "quarter": ["2024Q1"],
                "gdp_yoy": [5.3],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_GDP_YOY"],
            start_date="2024-01-01",
            end_date="2024-03-31",
        )

        # 2024Q1 -> 2024-01-01
        assert result["date"][0] == date(2024, 1, 1)

    def test_fetch_indicators_parses_daily_date(self) -> None:
        """Daily date string (YYYYMMDD) is parsed correctly."""
        from datetime import date

        from ditto_data.sources.tushare.adapters.macro import MacroTushareAdapter

        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "date": ["20240115"],
                "on": [1.75],
            }
        )

        adapter = MacroTushareAdapter(_client=mock_client)
        result = adapter.fetch_indicators(
            codes=["CN_CREDIT_TS"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert result["date"][0] == date(2024, 1, 15)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("obs_date", "expected"),
    [
        ((2025, 1, 1), (2025, 3, 31)),
        ((2025, 2, 15), (2025, 3, 31)),
        ((2025, 3, 31), (2025, 3, 31)),
        ((2025, 4, 1), (2025, 6, 30)),
        ((2025, 6, 30), (2025, 6, 30)),
        ((2025, 7, 1), (2025, 9, 30)),
        ((2025, 9, 30), (2025, 9, 30)),
        ((2025, 10, 1), (2025, 12, 31)),
        ((2025, 11, 20), (2025, 12, 31)),
        ((2025, 12, 31), (2025, 12, 31)),
    ],
)
def test_compute_china_macro_period_end_quarterly_all_dates(
    obs_date: tuple[int, int, int],
    expected: tuple[int, int, int],
) -> None:
    from datetime import date

    from ditto_data.sources.tushare.adapters.macro import compute_china_macro_period_end

    assert compute_china_macro_period_end(date(*obs_date), "quarterly") == date(
        *expected
    )
