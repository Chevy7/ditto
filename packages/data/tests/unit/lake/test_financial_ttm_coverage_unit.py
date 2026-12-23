"""Coverage unit tests for financial_ttm helpers, 8Q stability, and restatements."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.financial_ttm import (
    _as_float,
    _as_int,
    _is_period_affected_by_restatement,
    _merge_disclosure_fields,
    _parse_date,
    _pearson_corr,
    _prev_quarter_end,
    _quarter_index,
    _sample_std,
    build_financial_ttm,
    deduplicate_financial_disclosures,
)


class TestFinancialTtmHelpers:
    """Direct boundary tests for parsing and statistical primitives."""

    def test_as_float_and_as_int_edge_cases(self) -> None:
        assert _as_float(object()) is None
        assert _as_float("") is None
        assert _as_float("abc") is None
        assert _as_float("nan") is None
        assert _as_float("12.5") == pytest.approx(12.5)

        assert _as_int(None) is None
        assert _as_int(True) is None
        assert _as_int(3) == 3
        assert _as_int(4.0) == 4
        assert _as_int(float("nan")) is None
        assert _as_int(" 11 ") == 11
        assert _as_int("bad") is None
        assert _as_int("   ") is None
        assert _as_int(object()) is None

    def test_parse_date_formats_and_invalid_inputs(self) -> None:
        assert _parse_date(None) is None
        assert _parse_date(date(2025, 3, 31)) == date(2025, 3, 31)
        assert _parse_date("20250331") == date(2025, 3, 31)
        assert _parse_date("2025-03-31") == date(2025, 3, 31)
        assert _parse_date("2025-03-31T08:00:00") == date(2025, 3, 31)
        assert _parse_date("not-a-valid-iso-date") is None
        assert _parse_date("2025") is None

    def test_quarter_math_stats_and_restatement_checks(self) -> None:
        assert _prev_quarter_end(date(2025, 3, 31)) is None
        assert _prev_quarter_end(date(2025, 5, 31)) is None
        assert _quarter_index(date(2025, 5, 31)) is None

        assert _sample_std([1.0]) is None
        assert _sample_std([1.0, 3.0]) == pytest.approx(math_sqrt_2 := 2.0**0.5)
        assert math_sqrt_2 > 1.4

        assert _pearson_corr([1.0], [1.0]) is None
        assert _pearson_corr([1.0, 2.0], [1.0]) is None
        assert _pearson_corr([2.0, 2.0, 2.0], [1.0, 2.0, 3.0]) is None
        assert _pearson_corr([1.0, 2.0, 3.0], [2.0, 4.0, 6.0]) == pytest.approx(1.0)

        merged = _merge_disclosure_fields({"a": 1.0, "b": 2.0}, {"a": None, "b": 3.0})
        assert merged == {"a": 1.0, "b": 3.0}

        # Restatement affected checks
        assert (
            _is_period_affected_by_restatement(date(2024, 6, 30), date(2024, 6, 30))
            is False
        )
        assert (
            _is_period_affected_by_restatement(date(2024, 6, 30), date(2024, 3, 31))
            is True
        )
        # Within 12 quarters (8Q stability window)
        assert (
            _is_period_affected_by_restatement(date(2024, 6, 30), date(2022, 6, 30))
            is True
        )
        # Beyond 12 quarters
        assert (
            _is_period_affected_by_restatement(date(2024, 6, 30), date(2020, 3, 31))
            is False
        )
        # Non-quarter target_end returns False
        assert (
            _is_period_affected_by_restatement(date(2024, 5, 31), date(2023, 3, 31))
            is False
        )


class TestDeduplicateAndBuildFinancialTtmEdgeCases:
    """Tests for dedup nulls, 8Q stability, restatement, and fina erasures."""

    def test_dedup_empty_all_null_dates_and_backfill_date_ordering(
        self, tmp_path: Path
    ) -> None:
        empty = pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "period_end_date": pl.Date,
                "first_ann_date": pl.Date,
                "ann_date": pl.Date,
                "total_revenue": pl.Float64,
            }
        )
        res_empty = deduplicate_financial_disclosures(empty)
        assert res_empty.frame.is_empty()
        assert res_empty.dropped_null_date_rows == 0

        all_bad = pl.DataFrame(
            {
                "instrument_id": [1, None],
                "period_end_date": [None, date(2024, 12, 31)],
                "first_ann_date": [None, date(2025, 4, 1)],
                "ann_date": [None, date(2025, 4, 1)],
                "total_revenue": [100.0, 200.0],
            }
        )
        res_bad = deduplicate_financial_disclosures(all_bad)
        assert res_bad.frame.is_empty()
        assert res_bad.dropped_null_date_rows == 2

        # Two instruments with erasures: inst 1 has LATER ann_date than inst 2,
        # and ann_date is None on best row (backfilled from first_ann_date).
        store = LakeCatalogStore(tmp_path / "state")
        erased_df = pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2],
                "period_end_date": [date(2024, 12, 31)] * 4,
                "first_ann_date": [
                    date(2025, 4, 25),
                    date(2025, 4, 25),
                    date(2025, 4, 10),
                    date(2025, 4, 10),
                ],
                "ann_date": [None, None, date(2025, 4, 10), date(2025, 4, 10)],
                "statement_type": ["income"] * 4,
                "report_type": [1, 1, 1, 1],
                "update_flag": [0, 1, 0, 1],
                "total_revenue": [100.0, None, 200.0, None],
            }
        )
        res = deduplicate_financial_disclosures(erased_df, catalog_store=store)
        assert res.erased_field_count == 2
        assert res.frame.filter(pl.col("instrument_id") == 1)["ann_date"][0] == date(
            2025, 4, 25
        )
        anomalies = store.list_dq_anomalies(dataset_key="fin_statement_vintages")
        assert len(anomalies) == 1
        assert anomalies[0].trade_date == date(2025, 4, 25)

    def test_build_empty_and_all_dropped_returns_empty_ttm_schema(self) -> None:
        res_empty = build_financial_ttm(pl.DataFrame())
        assert res_empty.frame.is_empty()

        all_null_dates = pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["000001.SZ"],
                "period_end_date": [None],
                "first_ann_date": [None],
                "ann_date": [None],
                "total_revenue": [100.0],
            }
        )
        res_dropped = build_financial_ttm(all_null_dates)
        assert res_dropped.frame.is_empty()
        assert res_dropped.dropped_null_date_rows == 1

    def test_build_8q_stability_restatement_and_fina_erasure_without_store(
        self,
    ) -> None:
        # Construct 14 consecutive quarters (2021Q3 -> 2024Q4) with varying growth
        # so Q14 has full 8Q ROE, 8Q YoY ROE delta, and 8Q YoY revenue/profit growth.
        quarters: list[tuple[int, int, int]] = []
        for year in range(2021, 2025):
            for month, day in ((3, 31), (6, 30), (9, 30), (12, 31)):
                if (year, month) < (2021, 9):
                    continue
                quarters.append((year, month, day))

        rows: list[dict[str, object]] = []
        ytd_rev_by_year: dict[int, float] = {}
        ytd_np_by_year: dict[int, float] = {}
        for idx, (year, month, day) in enumerate(quarters):
            end_d = date(year, month, day)
            # Disclose ~1 month after quarter end
            ann_d = date(year + (1 if month == 12 else 0), (month % 12) + 1, 20)
            q_rev = 100.0 + idx * 12.0 + (idx % 3) * 7.0
            q_np = 15.0 + idx * 2.5 + ((idx + 1) % 4) * 3.0
            ytd_rev = (0.0 if month == 3 else ytd_rev_by_year.get(year, 0.0)) + q_rev
            ytd_np = (0.0 if month == 3 else ytd_np_by_year.get(year, 0.0)) + q_np
            ytd_rev_by_year[year] = ytd_rev
            ytd_np_by_year[year] = ytd_np
            rows.append(
                {
                    "instrument_id": 1,
                    # Exercise empty ticker branch on one row
                    "ticker": "" if idx == 1 else "000001.SZ",
                    "period_end_date": end_d,
                    "first_ann_date": ann_d,
                    "ann_date": ann_d,
                    "statement_type": "income",
                    "report_type": 1,
                    "update_flag": 0,
                    "total_revenue": ytd_rev,
                    "operating_profit": ytd_np * 1.2,
                    "net_profit_parent": ytd_np,
                    "basic_eps": ytd_np / 100.0,
                    "total_assets": 1000.0 + idx * 20.0,
                    "total_liabilities": 400.0 + idx * 5.0,
                    "parent_equity": 600.0 + idx * 15.0,
                    "operating_cash_flow": ytd_np * 1.1,
                }
            )

        # Add non-quarter period_end_date row to hit _quarter_index -> None branch
        rows.append(
            {
                "instrument_id": 1,
                "ticker": "000001.SZ",
                "period_end_date": date(2024, 5, 31),
                "first_ann_date": date(2024, 6, 15),
                "ann_date": date(2024, 6, 15),
                "statement_type": "income",
                "report_type": 1,
                "update_flag": 0,
                "total_revenue": 50.0,
                "operating_profit": 10.0,
                "net_profit_parent": 8.0,
                "basic_eps": 0.08,
                "total_assets": 1200.0,
                "total_liabilities": 450.0,
                "parent_equity": 750.0,
                "operating_cash_flow": 9.0,
            }
        )

        # Add a restatement of 2023-12-31 announced on 2025-02-10 (after 2024-12-31)
        rows.append(
            {
                "instrument_id": 1,
                "ticker": "000001.SZ",
                "period_end_date": date(2023, 12, 31),
                "first_ann_date": date(2025, 2, 10),
                "ann_date": date(2025, 2, 10),
                "statement_type": "income",
                "report_type": 4,
                "update_flag": 1,
                "total_revenue": ytd_rev_by_year[2023] + 50.0,
                "operating_profit": ytd_np_by_year[2023] * 1.25,
                "net_profit_parent": ytd_np_by_year[2023] + 10.0,
                "basic_eps": (ytd_np_by_year[2023] + 10.0) / 100.0,
                "total_assets": 1150.0,
                "total_liabilities": 420.0,
                "parent_equity": 730.0,
                "operating_cash_flow": ytd_np_by_year[2023] * 1.1,
            }
        )

        # Include fina_indicator with a late-NULL erasure so fina_erased_cols merges
        fina_df = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "end_date": [date(2024, 12, 31), date(2024, 12, 31)],
                "f_ann_date": [date(2025, 1, 20), date(2025, 1, 20)],
                "ann_date": [date(2025, 1, 20), date(2025, 1, 20)],
                "report_type": [1, 1],
                "update_flag": [0, 1],
                "profit_dedt": [120.0, None],
                "fcff": [80.0, 85.0],
                "grossprofit_margin": [35.0, 36.0],
            }
        )

        result = build_financial_ttm(
            pl.DataFrame(rows),
            fina_indicator=fina_df,
            reference_store=None,
            catalog_store=None,
        )

        assert result.erased_field_count == 1
        assert result.erased_fields_by_column == {"profit_dedt": 1}

        # Announcement on Mon 2025-01-20 becomes available on Tue 2025-01-21 (strict >).
        q4_2024 = result.frame.filter(
            (pl.col("period_end_date") == date(2024, 12, 31))
            & (pl.col("available_date") == date(2025, 1, 21))
        )
        assert q4_2024.height == 1
        assert q4_2024["roe_stability_8q"][0] is not None
        assert q4_2024["earnings_smoothness_8q"][0] is not None
        assert q4_2024["growth_stability_8q"][0] is not None
        assert q4_2024["deducted_net_profit_ttm"][0] == pytest.approx(120.0)

        # Restatement on Mon 2025-02-10 unlocks Tue 2025-02-11 and refreshes 2024-12-31.
        re_emitted = result.frame.filter(pl.col("available_date") == date(2025, 2, 11))
        assert date(2023, 12, 31) in re_emitted["period_end_date"].to_list()
        assert date(2024, 12, 31) in re_emitted["period_end_date"].to_list()

        # Non-quarter row produces null 8Q stability metrics (emitted on 2024-06-15
        # and refreshed on 2025-02-10 when prior fiscal year 2023-12-31 is restated).
        non_q = result.frame.filter(pl.col("period_end_date") == date(2024, 5, 31))
        assert non_q.height == 2
        assert non_q["roe_stability_8q"].is_null().all()

    def test_build_financial_ttm_handles_over_100_leading_null_rows(self) -> None:
        """超过 100 条前导 NULL 后出现浮点值时不触发 Polars 推断崩溃."""
        rows: list[dict[str, object]] = []
        for idx in range(120):
            rows.append(
                {
                    "instrument_id": idx + 1,
                    "ticker": f"{600000 + idx:06d}.SH",
                    "period_end_date": date(2024, 12, 31),
                    "first_ann_date": date(2025, 3, 20),
                    "ann_date": date(2025, 3, 20),
                    "report_type": 1,
                    "update_flag": 0,
                    "statement_type": "income",
                    "revenue": 100.0,
                    "net_profit": 10.0,
                    "operating_cash_flow": None,
                }
            )
        rows.append(
            {
                "instrument_id": 121,
                "ticker": "600121.SH",
                "period_end_date": date(2024, 12, 31),
                "first_ann_date": date(2025, 3, 20),
                "ann_date": date(2025, 3, 20),
                "report_type": 1,
                "update_flag": 0,
                "statement_type": "income",
                "revenue": 500.0,
                "net_profit": 50.0,
                "operating_cash_flow": 1.1891e8,
            }
        )

        result = build_financial_ttm(
            pl.DataFrame(rows, infer_schema_length=None),
            fina_indicator=None,
            reference_store=None,
            catalog_store=None,
        )

        assert result.frame.height == 121
        last_row = result.frame.filter(pl.col("instrument_id") == 121)
        assert last_row["ocf_ttm"][0] == pytest.approx(1.1891e8)
