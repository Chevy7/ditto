"""Keep known non-consolidated amounts out of the consolidated projection."""

import polars as pl

from ditto_data.catalog.dataset_spec import TUSHARE_CONSOLIDATED_REPORT_TYPES


def consolidated_statement_rows(frame: pl.DataFrame) -> pl.DataFrame:
    """Exclude known non-consolidated amounts from the consolidated projection."""
    if "source_report_type" not in frame.columns:
        return frame
    return frame.filter(
        pl.col("source_report_type")
        .is_in(TUSHARE_CONSOLIDATED_REPORT_TYPES)
        .fill_null(True)
    )
