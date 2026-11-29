"""Write-time L1/L2 quality gate for ingestion pipelines."""

from __future__ import annotations

import polars as pl
from ditto_data.catalog.metadata import has_equivalent_quality_constraints
from ditto_data.models.ingestion import IngestionResult
from ditto_data.quality.quality_types import WriteQualityLevel
from ditto_platform.foundation import WriteResult

from ditto_application.contracts import CheckDataQualityCommand
from ditto_application.processes.ingestion.ports import QualityCheckerProtocol
from ditto_application.processes.ingestion.result_handler import IngestionResultHandler


def run_write_quality_gate(
    df: pl.DataFrame,
    *,
    dataset: str,
    source: str,
    trade_date: str,
    quality_checker: QualityCheckerProtocol | None,
    result_handler: IngestionResultHandler,
    require_evidence: bool,
) -> tuple[pl.DataFrame, tuple[WriteQualityLevel, ...], bool, IngestionResult | None]:
    """Return rows, executed levels, an explicit substitute, or a write failure."""
    if quality_checker is None:
        return df, (), False, None
    checked_df, result = quality_checker.handle(
        CheckDataQualityCommand(
            df=df,
            dataset=dataset,
            context={"trade_date": trade_date},
        ),
    )
    equivalent = result.passed is None and has_equivalent_quality_constraints(
        dataset, source
    )
    if result.passed is None and require_evidence and not equivalent:
        return (
            checked_df,
            (),
            False,
            result_handler.handle_quality_rules_not_configured(dataset, trade_date),
        )
    if not result.has_errors:
        return checked_df, result.write_levels, equivalent, None
    return (
        checked_df,
        (),
        False,
        result_handler.handle_dq_blocked(
            dataset,
            trade_date,
            WriteResult(
                file_path="",
                checksum="",
                rows_written=0,
                rows_total=df.height,
                blocked=True,
            ),
        ),
    )
