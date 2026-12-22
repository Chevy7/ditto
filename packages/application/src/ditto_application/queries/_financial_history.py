"""Point-in-time selection from Tier 1 ``fin_statement_vintages`` statements."""

from __future__ import annotations

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError

__all__ = ["read_financial_history"]

_DATASET_TO_STATEMENT_TYPE: dict[str, str] = {
    "balance_sheet": "balance",
    "balancesheet": "balance",
    "balance": "balance",
    "income_statement": "income",
    "income": "income",
    "cash_flow": "cashflow",
    "cashflow": "cashflow",
    "fina_indicator": "fina_indicator",
}
_CONSOLIDATED_REPORT_TYPES: tuple[int, ...] = (1, 4, 5, 11)


def read_financial_history(
    lake_market: LakeMarketReader,
    dataset: str,
    instrument_id: int,
    clock: QueryClock,
) -> pl.DataFrame | None:
    """Read PIT-visible consolidated financial statements for one instrument."""
    statement_type = _DATASET_TO_STATEMENT_TYPE.get(dataset, dataset)
    try:
        versions = lake_market.query_dataset(
            "fin_statement_vintages",
            clock=clock,
            instrument_ids=[instrument_id],
        )
    except (KeyError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
        raise AppQueryError(f"{dataset} lake query failed: {exc}") from exc

    if versions.is_empty():
        return None

    if "statement_type" in versions.columns:
        if statement_type == "balance":
            versions = versions.filter(
                pl.col("statement_type").is_in(["balance", "balancesheet"])
            )
        else:
            versions = versions.filter(pl.col("statement_type") == statement_type)
    if versions.is_empty():
        return None

    if "report_type" in versions.columns:
        versions = versions.filter(
            pl.col("report_type").is_in(_CONSOLIDATED_REPORT_TYPES).fill_null(True)
        )
    if versions.is_empty():
        return None

    version_id = lake_market.version_id("fin_statement_vintages")
    knowledge_expr = pl.coalesce(["first_ann_date", "ann_date"])
    return (
        versions.with_columns(knowledge_expr.alias("_knowledge_date"))
        .sort(
            ["period_end_date", "_knowledge_date", "update_flag"],
            descending=True,
            nulls_last=True,
        )
        .unique("period_end_date", keep="first", maintain_order=True)
        .with_columns(
            pl.col("period_end_date").alias("report_date"),
            pl.col("_knowledge_date").alias("knowledge_date"),
            pl.col("_knowledge_date").alias("effective_from"),
            pl.lit(None, dtype=pl.Date).alias("effective_to"),
            pl.lit(version_id).alias("data_version_id"),
        )
        .drop("_knowledge_date")
        .sort("period_end_date", descending=True)
    )
