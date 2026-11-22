"""Financial factor values shared by publication qualification and execution."""

import polars as pl


def qualified_roe() -> pl.Expr:
    """Only divide finite values from the same known reporting period."""
    same_period = pl.col("income_report_date") == pl.col("balance_report_date")
    return pl.when(same_period).then(_statement_ratio("net_profit", "net_assets"))


def qualified_net_margin() -> pl.Expr:
    """Use the same finite margin requirement in qualification and execution."""
    return _statement_ratio("net_profit", "revenue")


def statement_factor_values(inputs: pl.LazyFrame) -> pl.LazyFrame:
    """Calculate the same accounting factors for both PIT statement readers."""
    return inputs.select(
        "instrument_id",
        qualified_roe().alias("roe"),
        qualified_net_margin().alias("net_margin"),
        pl.when(pl.col("eps").is_finite()).then(pl.col("eps")).alias("eps"),
    )


def _statement_ratio(numerator: str, denominator: str) -> pl.Expr:
    top, bottom = pl.col(numerator), pl.col(denominator)
    ratio = top / bottom
    return pl.when(top.is_finite() & bottom.is_finite() & ratio.is_finite()).then(ratio)
