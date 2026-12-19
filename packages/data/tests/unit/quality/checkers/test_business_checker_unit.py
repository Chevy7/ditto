"""Tests for BusinessChecker."""

import polars as pl
import pytest
from ditto_data.quality.checkers.business import BusinessChecker
from ditto_data.quality.quality_types import DQLevel, DQSeverity


class TestBusinessChecker:
    """Test cases for BusinessChecker."""

    def setup_method(self) -> None:
        """Set up test environment."""
        self.checker = BusinessChecker()

    def test_check_positive_values_pass(self) -> None:
        """Test positive check with valid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "open": [10.0, 20.0, 30.0],
                "close": [10.5, 20.5, 30.5],
            }
        )

        rules = [
            {
                "rule": "positive",
                "columns": ["open", "close"],
                "message": "Prices must be positive",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 0

    def test_check_positive_values_fail(self) -> None:
        """Test positive check with negative values."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "open": [10.0, -5.0, 30.0],  # One negative
                "close": [10.5, 20.5, 30.5],
            }
        )

        rules = [
            {
                "rule": "positive",
                "columns": ["open", "close"],
                "message": "Prices must be positive",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 1
        assert issues[0].rule_name == "positive"
        assert issues[0].severity == DQSeverity.WARNING
        assert issues[0].level == DQLevel.BUSINESS
        assert issues[0].affected_rows == 1

    def test_check_ohlc_consistency_pass(self) -> None:
        """Test OHLC consistency check with valid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "open": [10.0, 20.0],
                "high": [10.5, 20.8],
                "low": [9.8, 19.5],
                "close": [10.2, 20.5],
            }
        )

        rules = [
            {
                "rule": "expression",
                "name": "ohlc_consistency",
                "expr": "high >= low",
                "message": "OHLC relationship violated",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 0

    def test_check_ohlc_consistency_fail(self) -> None:
        """Test OHLC consistency check with invalid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "open": [10.5, 20.0],
                "high": [10.0, 14.0],  # high < open
                "low": [10.8, 16.0],  # low > open
                "close": [10.1, 15.5],
            }
        )

        rules = [
            {
                "rule": "expression",
                "name": "ohlc_consistency",
                "expr": "high >= low",
                "message": "OHLC relationship violated",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 1
        assert issues[0].rule_name == "ohlc_consistency"
        assert issues[0].severity == DQSeverity.WARNING
        assert issues[0].affected_rows == 2

    def test_check_range_pass(self) -> None:
        """Test range check with valid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "weight": [0.3, 0.4, 0.3],  # All in [0, 1]
            }
        )

        rules = [
            {
                "rule": "range_check",
                "column": "weight",
                "min": 0.0,
                "max": 1.0,
                "message": "Weight out of range",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 0

    def test_check_range_fail(self) -> None:
        """Test range check with invalid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "weight": [0.3, -0.1, 1.5],  # Two out of range
            }
        )

        rules = [
            {
                "rule": "range_check",
                "column": "weight",
                "min": 0.0,
                "max": 1.0,
                "message": "Weight out of range",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 1
        assert issues[0].rule_name == "range_check"
        assert issues[0].affected_rows == 2

    def test_check_range_accepts_string_numeric_bounds(self) -> None:
        """Range bounds may arrive as strings from config/runtime payloads."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "value": [1.0, 2e15, -2e15],
            }
        )

        rules = [
            {
                "rule": "range_check",
                "column": "value",
                "min": "-1e15",
                "max": "1e15",
                "message": "Value out of range",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 1
        assert issues[0].rule_name == "range_check"
        assert issues[0].affected_rows == 2

    def test_check_no_zero_volume_pass(self) -> None:
        """Test no zero volume check with valid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "volume": [1000, 2000, 3000],
            }
        )

        rules = [
            {"rule": "no_zero_volume", "column": "volume", "message": "Volume is zero"}
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 0

    def test_check_no_zero_volume_fail(self) -> None:
        """Test no zero volume check with zero values."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "volume": [1000, 0, 3000],  # One zero
            }
        )

        rules = [
            {"rule": "no_zero_volume", "column": "volume", "message": "Volume is zero"}
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 1
        assert issues[0].rule_name == "no_zero_volume"
        assert issues[0].affected_rows == 1

    def test_check_positive_missing_column(self) -> None:
        """Test positive check with missing column."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                # open column missing
                "close": [10.5, 20.5, 30.5],
            }
        )

        rules = [
            {
                "rule": "positive",
                "columns": ["open", "close"],
                "message": "Prices must be positive",
            }
        ]

        # local-214 D2.5: missing column must fail closed instead of silent skip.
        with pytest.raises(ValueError, match="unknown column"):
            self.checker.check(df, rules)

    def test_check_volume_amount_consistency_pass(self) -> None:
        """Test volume/amount consistency check with valid data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "volume": [1000, 2000, 3000],
                "amount": [10000.0, 20000.0, 30000.0],  # All positive
            }
        )

        rules = [
            {
                "rule": "volume_amount_consistency",
                "message": "Volume/amount inconsistency",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 0

    def test_check_volume_amount_consistency_fail(self) -> None:
        """Test volume/amount consistency check with inconsistent data."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "volume": [1000, 2000, 3000],
                "amount": [10000.0, 0.0, -100.0],  # Zero/negative amount
            }
        )

        rules = [
            {
                "rule": "volume_amount_consistency",
                "message": "Volume/amount inconsistency",
            }
        ]

        issues = self.checker.check(df, rules)

        assert len(issues) == 1
        assert issues[0].rule_name == "volume_amount_consistency"
        assert issues[0].severity == DQSeverity.WARNING
        assert issues[0].level == DQLevel.BUSINESS
        assert issues[0].affected_rows == 2  # Two rows with inconsistency

    def test_check_volume_amount_consistency_missing_columns(self) -> None:
        """Test volume/amount consistency check with missing columns."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "volume": [1000, 2000, 3000],
                # amount column missing
            }
        )

        rules = [
            {
                "rule": "volume_amount_consistency",
                "message": "Volume/amount inconsistency",
            }
        ]

        # local-214 D2.5: missing columns must fail closed instead of silent skip.
        with pytest.raises(ValueError, match="unknown column"):
            self.checker.check(df, rules)

    def test_all_five_formerly_silent_expression_rules_fire(self) -> None:
        """Verify all 5 YAML expression rules in config/default/dq_rules fire."""
        # 1. balance_sheet.yml: asset_liability_relation
        bs_issues = self.checker.check(
            pl.DataFrame(
                {"total_assets": [100.0, 50.0], "total_liabilities": [60.0, 80.0]}
            ),
            [
                {
                    "rule": "expression",
                    "name": "asset_liability_relation",
                    "expr": "total_assets >= total_liabilities",
                    "message": "资不抵债",
                }
            ],
        )
        assert len(bs_issues) == 1
        assert bs_issues[0].rule_name == "asset_liability_relation"
        assert bs_issues[0].affected_rows == 1

        # 2. corporate_actions.yml: valid_action_type
        ca_issues = self.checker.check(
            pl.DataFrame({"action_type": ["dividend", "unknown_type"]}),
            [
                {
                    "rule": "expression",
                    "name": "valid_action_type",
                    "expr": (
                        "action_type IN ('split', 'dividend', 'rights_issue', "
                        "'bonus_share', 'spinoff', 'merger', 'delisting')"
                    ),
                    "message": "未知类型",
                }
            ],
        )
        assert len(ca_issues) == 1
        assert ca_issues[0].rule_name == "valid_action_type"
        assert ca_issues[0].affected_rows == 1

        # 3. macro_indicators.yml: valid_frequency
        macro_issues = self.checker.check(
            pl.DataFrame({"frequency": ["daily", "hourly"]}),
            [
                {
                    "rule": "expression",
                    "name": "valid_frequency",
                    "expr": (
                        "frequency IN ('daily', 'weekly', 'monthly', "
                        "'quarterly', 'annual')"
                    ),
                    "message": "未知频率",
                }
            ],
        )
        assert len(macro_issues) == 1
        assert macro_issues[0].rule_name == "valid_frequency"
        assert macro_issues[0].affected_rows == 1

        # 4. pledge_ratio.yml: pledge_ratio_range
        pledge_issues = self.checker.check(
            pl.DataFrame({"pledge_ratio": [0.2, 1.5, -0.05]}),
            [
                {
                    "rule": "expression",
                    "name": "pledge_ratio_range",
                    "expr": "pledge_ratio >= 0 AND pledge_ratio <= 1",
                    "message": "质押越界",
                }
            ],
        )
        assert len(pledge_issues) == 1
        assert pledge_issues[0].rule_name == "pledge_ratio_range"
        assert pledge_issues[0].affected_rows == 2

        # 5. stock_daily.yml: amount_volume_consistency
        amt_issues = self.checker.check(
            pl.DataFrame(
                {
                    "close": [10.0, 10.0, 10.0],
                    "volume": [100.0, 100.0, 100.0],
                    "amount": [1050.0, 500.0, 0.0],
                }
            ),
            [
                {
                    "rule": "expression",
                    "name": "amount_volume_consistency",
                    "expr": "amount >= close * volume OR amount == 0",
                    "message": "量价额异常",
                }
            ],
        )
        assert len(amt_issues) == 1
        assert amt_issues[0].rule_name == "amount_volume_consistency"
        assert amt_issues[0].affected_rows == 1

    def test_all_five_formerly_silent_ratio_range_check_rules_fire(self) -> None:
        """Verify min_ratio/max_ratio range_check rules fire with pre_close or lag."""
        # With pre_close (stock_daily / etf_daily / index_daily)
        stock_df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "pre_close": [10.0, 10.0, 10.0],
                "close": [10.5, 12.5, 0.05],  # 1.05 ok, 1.25 > 1.11, 0.005 < 0.01
            }
        )
        stock_issues = self.checker.check(
            stock_df,
            [
                {
                    "rule": "range_check",
                    "column": "close",
                    "min_ratio": 0.01,
                    "max_ratio": 1.11,
                    "message": "收盘价涨跌幅超出正常范围",
                }
            ],
        )
        assert len(stock_issues) == 1
        assert stock_issues[0].rule_name == "range_check"
        assert stock_issues[0].affected_rows == 2

        # Without pre_close (commodity/fx), use per-symbol lag sorted by trade_date
        fx_df = pl.DataFrame(
            {
                "symbol": ["USDCNY", "USDCNY", "USDCNY", "EURCNY", "EURCNY"],
                "trade_date": [1, 2, 3, 1, 2],
                "close": [
                    7.0,
                    7.1,
                    8.0,
                    7.8,
                    7.2,
                ],  # USDCNY day3 +12.7%, EURCNY day2 -7.7%
            }
        )
        fx_issues = self.checker.check(
            fx_df,
            [
                {
                    "rule": "range_check",
                    "column": "close",
                    "min_ratio": 0.95,
                    "max_ratio": 1.05,
                    "message": "外汇涨跌幅越界",
                }
            ],
        )
        assert len(fx_issues) == 1
        assert fx_issues[0].rule_name == "range_check"
        assert fx_issues[0].affected_rows == 2

    def test_range_check_exempts_unrestricted_ipo_rows(self) -> None:
        """Unrestricted IPO sessions should not trip normal price-limit bounds."""
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "pre_close": [10.0, 10.0],
                "close": [
                    35.0,
                    14.5,
                ],  # row 1 unrestricted IPO (+250%), row 2 main (+45%)
                "limit_rule": ["unrestricted", "main_10pct"],
            }
        )
        issues = self.checker.check(
            df,
            [
                {
                    "rule": "range_check",
                    "column": "close",
                    "min_ratio": 0.01,
                    "max_ratio": 1.31,
                    "message": "收盘价涨跌幅超出正常范围",
                }
            ],
        )
        assert len(issues) == 1
        assert issues[0].rule_name == "range_check"
        assert issues[0].affected_rows == 1

    def test_positive_and_ohlc_exempt_zero_volume_open_high_low_but_enforce_close(
        self,
    ) -> None:
        """Zero-volume ETF/equity bars carry open=high=low=0, close=pre_close > 0."""
        zero_vol_ok = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "open": [0.0, 1.00],
                "high": [0.0, 1.02],
                "low": [0.0, 0.99],
                "close": [100.0, 1.01],
                "volume": [0.0, 1000.0],
            }
        )
        rules = [
            {
                "rule": "positive",
                "columns": ["open", "high", "low", "close"],
                "message": "OHLC must be positive",
            },
            {
                "rule": "expression",
                "name": "ohlc_consistency",
                "expr": "high >= low",
                "message": "OHLC violated",
            },
        ]
        assert self.checker.check(zero_vol_ok, rules) == []

        # Non-positive close is ALWAYS rejected, even when volume == 0
        bad_close = zero_vol_ok.with_columns(
            pl.when(pl.col("instrument_id") == 1)
            .then(0.0)
            .otherwise(pl.col("close"))
            .alias("close")
        )
        issues = self.checker.check(bad_close, rules)
        assert any(i.rule_name == "positive" and i.affected_rows == 1 for i in issues)

        # Negative O/H/L on volume==0 is NEVER exempted
        neg_open = zero_vol_ok.with_columns(
            pl.when(pl.col("instrument_id") == 1)
            .then(-1.0)
            .otherwise(pl.col("open"))
            .alias("open")
        )
        neg_issues = self.checker.check(neg_open, rules)
        assert any(
            i.rule_name == "positive" and i.affected_rows == 1 for i in neg_issues
        )

        # Non-zero inverted OHLC on volume==0 is NEVER exempted
        inverted_zero_vol = pl.DataFrame(
            {
                "instrument_id": [1],
                "open": [10.0],
                "high": [8.0],
                "low": [12.0],
                "close": [10.0],
                "volume": [0.0],
            }
        )
        inv_issues = self.checker.check(inverted_zero_vol, rules)
        assert any(
            i.rule_name == "ohlc_consistency" and i.affected_rows == 1
            for i in inv_issues
        )

        # NULL or negative volume is NEVER exempted
        null_or_neg_vol = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "open": [0.0, 0.0],
                "high": [0.0, 0.0],
                "low": [0.0, 0.0],
                "close": [100.0, 100.0],
                "volume": [None, -10.0],
            }
        )
        vol_issues = self.checker.check(null_or_neg_vol, rules)
        assert any(
            i.rule_name == "positive" and i.affected_rows == 2 for i in vol_issues
        )
        assert any(
            i.rule_name == "ohlc_consistency" and i.affected_rows == 2
            for i in vol_issues
        )
