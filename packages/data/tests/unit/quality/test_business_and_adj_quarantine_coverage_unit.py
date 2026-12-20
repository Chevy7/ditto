"""Coverage unit tests for BusinessChecker and adj_quarantine edge cases."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.quality.adj_quarantine import (
    ADJ_STATUS_OK,
    ADJ_STATUS_SUSPECT_JUMP,
    _extract_ex_dividend_pairs,
    _merge_refetched_adj,
    detect_unexplained_adj_jumps,
    infer_exchange_ex_dividend_dates,
    quarantine_adj_factor_jumps,
)
from ditto_data.quality.checkers.business import (
    BusinessChecker,
    _coerce_float_bound,
    _coerce_range_bound,
    _ExprParseError,
    _SafeRuleExprParser,
)


class TestSafeRuleExprParserAndBusinessChecker:
    """Behavioral and parser branch coverage for L2 BusinessChecker."""

    def test_expression_operators_not_in_numeric_in_additive_unary_and_strings(
        self,
    ) -> None:
        df = pl.DataFrame(
            {
                "open": [10.0, 10.0, 10.0],
                "high": [12.0, 9.0, 11.0],
                "low": [9.5, 11.0, 10.0],
                "close": [11.0, 10.0, 10.5],
                "market": ["SSE", "BJ", "SZSE"],
                "status": [1.0, -2.0, 5.0],
                "is_valid": [True, False, True],
            }
        )
        checker = BusinessChecker()
        rules = [
            {
                "rule": "expression",
                "name": "not_rule",
                "expr": "NOT (high < low)",
            },
            {
                "rule": "expression",
                "name": "not_in_rule",
                "expr": "market NOT IN ('BJ', 'HK')",
            },
            {
                "rule": "expression",
                "name": "numeric_in_rule",
                "expr": "status IN (1, -2, 3.5)",
            },
            {
                "rule": "expression",
                "name": "arithmetic_and_unary",
                "expr": "((high - low) + 1 >= 1) AND (-close < 0)",
            },
            {
                "rule": "expression",
                "name": "string_literal_eq",
                "expr": "market == 'SSE'",
            },
            {
                "rule": "expression",
                "name": "bare_bool_col",
                "expr": "is_valid",
            },
            {
                "rule": "expression",
                "name": "bare_bool_and_cmp",
                "expr": "is_valid AND close > 0",
            },
        ]

        issues = checker.check(df, rules)
        by_name = {issue.rule_name: issue.affected_rows for issue in issues}

        assert by_name["not_rule"] == 1
        assert by_name["not_in_rule"] == 1
        assert by_name["numeric_in_rule"] == 1
        assert by_name["arithmetic_and_unary"] == 1
        assert by_name["string_literal_eq"] == 2
        assert by_name["bare_bool_col"] == 1
        assert by_name["bare_bool_and_cmp"] == 1

    @pytest.mark.parametrize(
        "bad_expr",
        [
            "close > 0 open",  # trailing token
            "close >",  # EOF in primary
            "close > )",  # unexpected primary token
            "market IN (",  # unterminated IN list
            "market IN ('A'",  # EOF in _consume(')')
            "market IN (foo)",  # non-literal in IN list
            "status IN (-'a')",  # expected NUMBER got STRING in _consume
            "(close > 0 ,",  # expected ')' got ',' (same OP kind, wrong value)
        ],
    )
    def test_expression_parse_errors_fail_safely_without_raising(
        self, bad_expr: str
    ) -> None:
        df = pl.DataFrame({"close": [10.0], "market": ["SSE"], "status": [1.0]})
        checker = BusinessChecker()
        issues = checker.check(
            df,
            [{"rule": "expression", "name": "broken_expr", "expr": bad_expr}],
        )
        assert issues == []

    def test_tokenizer_rejects_illegal_character(self) -> None:
        with pytest.raises(_ExprParseError, match="Unexpected token"):
            _SafeRuleExprParser("close @ 10", {"close"})

    def test_expression_missing_column_fails_closed_and_blank_expr_is_noop(
        self,
    ) -> None:
        df = pl.DataFrame({"close": [10.0]})
        checker = BusinessChecker()
        issues = checker.check(
            df,
            [
                {"rule": "expression", "name": "blank", "expr": "   "},
                {"rule": "expression", "name": "non_str", "expr": None},
                {"rule": "unknown_rule_type"},
            ],
        )
        assert issues == []

        # local-214 D2.5: BusinessChecker rules fail closed on unknown columns.
        for bad_rule in (
            {"rule": "expression", "name": "missing_col", "expr": "nonexistent > 0"},
            {"rule": "expression", "name": "ohlc_missing", "expr": "high >= low"},
            {"rule": "range_check", "column": "missing_col", "min": 0},
            {"rule": "no_zero_volume", "column": "missing_vol"},
        ):
            with pytest.raises(ValueError, match="unknown column"):
                checker.check(df, [bad_rule])

    def test_range_and_ratio_bound_coercions_and_entity_date_combinations(self) -> None:
        # Direct coercion edge cases
        assert _coerce_range_bound(date(2025, 1, 1), pl.String()) == "2025-01-01"
        assert _coerce_range_bound("B", pl.String()) == "B"
        assert _coerce_range_bound("not_a_number", pl.Float64()) == "not_a_number"
        assert _coerce_float_bound("0.85") == pytest.approx(0.85)
        assert _coerce_float_bound("not_a_float") is None
        assert _coerce_float_bound(object()) is None

        checker = BusinessChecker()

        # Empty DataFrame ratio check returns 0 violations
        empty_df = pl.DataFrame({"close": pl.Series([], dtype=pl.Float64)})
        assert (
            checker.check(
                empty_df,
                [
                    {
                        "rule": "range_check",
                        "column": "close",
                        "min_ratio": "0.5",
                        "max_ratio": "1.5",
                    }
                ],
            )
            == []
        )

        # Entity column without trade_date
        entity_only = pl.DataFrame(
            {"ts_code": ["A", "A", "B", "B"], "close": [10.0, 20.0, 10.0, 10.5]}
        )
        issues_entity = checker.check(
            entity_only,
            [{"rule": "range_check", "column": "close", "max_ratio": "1.5"}],
        )
        assert len(issues_entity) == 1
        assert issues_entity[0].affected_rows == 1

        # trade_date without entity column
        date_only = pl.DataFrame(
            {
                "trade_date": [date(2025, 1, 2), date(2025, 1, 1)],
                "close": [25.0, 10.0],
            }
        )
        issues_date = checker.check(
            date_only,
            [{"rule": "range_check", "column": "close", "max_ratio": 1.5}],
        )
        assert len(issues_date) == 1
        assert issues_date[0].affected_rows == 1

        # Neither entity nor trade_date (plus string bounds on non-numeric col)
        plain = pl.DataFrame({"close": [10.0, 2.0, 2.1], "grade": ["A", "Z", "B"]})
        issues_plain = checker.check(
            plain,
            [
                {"rule": "range_check", "column": "close", "min_ratio": "0.5"},
                {"rule": "range_check", "column": "grade", "min": "A", "max": "M"},
            ],
        )
        assert [issue.affected_rows for issue in issues_plain] == [1, 1]

        # Direct _count_ratio_violations with both ratios None returns 0
        assert (
            BusinessChecker._count_ratio_violations(
                plain, column="close", min_ratio=None, max_ratio=None
            )
            == 0
        )


class TestAdjQuarantineEdgeCases:
    """Behavioral coverage for adj_quarantine helpers and failure/edge branches."""

    def test_extract_ex_dividend_pairs_handles_none_empty_missing_cols_and_mixed_types(
        self,
    ) -> None:
        assert _extract_ex_dividend_pairs(None) == set()
        assert _extract_ex_dividend_pairs(pl.DataFrame()) == set()
        assert _extract_ex_dividend_pairs(pl.DataFrame({"instrument_id": [1]})) == set()
        # Non-date values in ex_date column are skipped safely
        non_date_df = pl.DataFrame(
            {"instrument_id": [1], "ex_date": ["2025-05-01"]},
        )
        assert _extract_ex_dividend_pairs(non_date_df) == set()

        # Valid date rows using ex_dividend_date column name
        valid_df = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ex_dividend_date": [date(2025, 5, 1), date(2025, 5, 2)],
            }
        )
        assert _extract_ex_dividend_pairs(valid_df) == {
            (1, date(2025, 5, 1)),
            (2, date(2025, 5, 2)),
        }

    def test_infer_exchange_and_detect_empty_or_missing_columns(self) -> None:
        assert infer_exchange_ex_dividend_dates(pl.DataFrame()) == set()
        assert (
            infer_exchange_ex_dividend_dates(
                pl.DataFrame({"instrument_id": [1], "trade_date": [date(2025, 1, 2)]})
            )
            == set()
        )
        assert detect_unexplained_adj_jumps(pl.DataFrame()) == []
        assert (
            detect_unexplained_adj_jumps(
                pl.DataFrame({"instrument_id": [1], "trade_date": [date(2025, 1, 2)]})
            )
            == []
        )

    def test_detect_non_positive_adj_null_date_minimal_cols_and_prior_overlap(
        self,
    ) -> None:
        d1, d2, d3 = date(2025, 5, 1), date(2025, 5, 2), date(2025, 5, 5)
        # Minimal columns (no ts_code/is_suspended/close) + null date + non-positive adj
        frame = pl.DataFrame(
            {
                "instrument_id": [10, 10, 10],
                "trade_date": [None, d1, d2],
                "adj_factor": [1.0, 1.0, 0.0],
            }
        )
        # prior_frame contains only overlapping keys so prior_subset is empty
        prior_overlap = pl.DataFrame(
            {
                "instrument_id": [10, 99],
                "trade_date": [d1, d3],
                "adj_factor": [1.0, 1.0],
            }
        )
        anomalies = detect_unexplained_adj_jumps(frame, prior_frame=prior_overlap)
        assert len(anomalies) == 1
        assert anomalies[0].instrument_id == 10
        assert anomalies[0].ts_code == "10"
        assert anomalies[0].trade_date == d2
        assert "non-positive" in anomalies[0].reason

    def test_alternating_jumps_flagged_even_when_dates_marked_as_ex_dividend(
        self,
    ) -> None:
        d1, d2, d3 = date(2025, 5, 1), date(2025, 5, 2), date(2025, 5, 5)
        frame = pl.DataFrame(
            {
                "instrument_id": [7, 7, 7],
                "ts_code": ["920627.BJ"] * 3,
                "trade_date": [d1, d2, d3],
                "adj_factor": [1.0, 1.5, 1.0],
            }
        )
        # Mark both jump dates as ex-div so initial ratio scan skips them;
        # alternating reverse jump detector must still catch BOTH d2 and d3.
        ex_df = pl.DataFrame(
            {"instrument_id": [7, 7], "ex_date": [d2, d3]},
        )
        anomalies = detect_unexplained_adj_jumps(frame, dividend_ex_dates=ex_df)
        assert [a.trade_date for a in anomalies] == [d2, d3]
        assert all("Alternating reverse" in a.reason for a in anomalies)

    def test_merge_refetched_adj_handles_empty_or_missing_schema(self) -> None:
        base = pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2025, 5, 2)],
                "adj_factor": [1.0],
            }
        )
        assert _merge_refetched_adj(
            base, 1, pl.DataFrame(), adj_col="adj_factor"
        ).equals(base)
        assert _merge_refetched_adj(
            base, 1, pl.DataFrame({"other": [1.0]}), adj_col="adj_factor"
        ).equals(base)

    def test_quarantine_empty_frame_refetch_exception_and_prior_frame_healing(
        self, tmp_path: Path
    ) -> None:
        # Empty frame without adj_status column
        empty_no_status = pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "adj_factor": pl.Float64,
            }
        )
        res_empty = quarantine_adj_factor_jumps(empty_no_status)
        assert res_empty.frame.is_empty()
        assert "adj_status" in res_empty.frame.columns

        # Empty frame already having adj_status column
        empty_with_status = empty_no_status.with_columns(
            pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status")
        )
        res_empty_2 = quarantine_adj_factor_jumps(empty_with_status)
        assert res_empty_2.frame.columns == empty_with_status.columns

        d1, d2 = date(2025, 5, 1), date(2025, 5, 2)
        prior = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["920145.BJ", "920627.BJ"],
                "trade_date": [d1, d1],
                "close": [10.0, 20.0],
                "pre_close": [10.0, 20.0],
                "adj_factor": [2.0, 3.0],
            }
        )
        incoming = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["920145.BJ", "920627.BJ"],
                "trade_date": [d2, d2],
                "close": [10.1, 20.2],
                "pre_close": [10.0, 20.0],
                "adj_factor": [1.0, 1.0],  # Both jump relative to prior
            }
        )

        def _refetch(ts_code: str) -> pl.DataFrame:
            if ts_code == "920145.BJ":
                # Heal both prior and incoming dates to consistent base 2.0
                return pl.DataFrame(
                    {"trade_date": [d1, d2], "adj_factor": [2.0, 2.0]},
                )
            raise RuntimeError("transient tushare timeout")

        # Run without catalog_store (tests catalog_store=None branch too)
        result = quarantine_adj_factor_jumps(
            incoming,
            prior_frame=prior,
            refetch_instrument=_refetch,
            catalog_store=None,
        )
        assert result.refetched_ts_codes == ("920145.BJ", "920627.BJ")
        assert result.healed_ts_codes == ("920145.BJ",)
        assert result.quarantined_ts_codes == ("920627.BJ",)
        statuses = dict(
            result.frame.select("ts_code", "adj_status").iter_rows(),
        )
        assert statuses == {
            "920145.BJ": ADJ_STATUS_OK,
            "920627.BJ": ADJ_STATUS_SUSPECT_JUMP,
        }

        # Run with catalog_store to confirm anomaly persisted
        store = LakeCatalogStore(tmp_path / "state")
        quarantine_adj_factor_jumps(
            incoming,
            prior_frame=prior,
            refetch_instrument=_refetch,
            catalog_store=store,
        )
        recorded = store.list_dq_anomalies(dataset_key="eq_bars_daily")
        assert len(recorded) == 1
        assert recorded[0].ts_code == "920627.BJ"
