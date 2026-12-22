"""Application coordinator for scheduled data-quality batches (Data Layer v2)."""

from __future__ import annotations

from datetime import date

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput
from ditto_data.quality.quality_types import DQIssue
from ditto_data.services.lake_market import LakeMarketReader
from ditto_platform.foundation import logger
from ditto_platform.services import AlertManager, NotificationLevel

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.quality.batch_policy import (
    DEFAULT_QUALITY_DATASETS,
    quality_asset_class,
)
from ditto_application.processes.quality.patrol import QualityPatrolService
from ditto_application.processes.quality.types import (
    QualityBatchDatasetResult,
    QualityBatchRequest,
    QualityBatchResult,
)
from ditto_application.queries.metadata import MetadataQueryFacade

__all__ = ["QualityBatchCoordinator"]

_DATASET_TO_LAKE_KEY: dict[str, str] = {
    "stock_daily": "eq_bar_daily",
    "adj_factor": "eq_bar_daily",
    "stock_status": "ref_security_status_intervals",
    "valuation_metrics": "eq_valuation_daily",
    "moneyflow": "eq_moneyflow_daily",
    "cyq_perf": "eq_chip_distribution_daily",
    "balance_sheet": "fin_statement_vintages",
    "income_statement": "fin_statement_vintages",
    "cash_flow": "fin_statement_vintages",
    "dividend": "corp_dividend_events",
    "corporate_actions": "corp_dividend_events",
    "etf_daily": "etf_bar_daily",
    "index_daily": "idx_bar_daily",
    "index_weight": "idx_constituent_weight_monthly",
    "margin_trading": "eq_margin_daily",
    "pledge_ratio": "corp_equity_pledge_weekly",
    "macro_indicators": "macro_cn_indicator_vintages",
    "fx_daily": "fx_bar_daily",
    "commodity_daily": "commodity_spot_bar_daily",
}


class QualityBatchCoordinator:
    """Coordinate Lake v2 watermark/DQ anomaly checks and L3 patrol checks."""

    def __init__(
        self,
        *,
        patrol: QualityPatrolService,
        metadata: MetadataQueryFacade,
        lake_market: LakeMarketReader,
        alert_manager: AlertManager,
    ) -> None:
        self._patrol = patrol
        self._metadata = metadata
        self._lake_market = lake_market
        self._alert_manager = alert_manager

    def run(self, request: QualityBatchRequest) -> QualityBatchResult:
        """Run configured L3 patrol & Tier 2 ``dq_anomalies`` checks."""
        trade_date = self._resolve_trade_date(request.trade_date)
        datasets = (
            DEFAULT_QUALITY_DATASETS if request.datasets is None else request.datasets
        )
        results: dict[str, QualityBatchDatasetResult] = {}
        all_issues: list[DQIssue] = []
        for dataset in datasets:
            dataset_result, issues = self._check_dataset(
                dataset=dataset,
                trade_date=trade_date,
                market_wide=request.market_wide,
            )
            results[dataset] = dataset_result
            all_issues.extend(issues)
        alert_issues = tuple(
            issue for issue in all_issues if issue.severity.value == "alert"
        )
        if alert_issues:
            self._send_batch_alert(trade_date, alert_issues)
        return QualityBatchResult(
            trade_date=trade_date,
            datasets_checked=tuple(datasets),
            total_issues=len(all_issues),
            alert_count=len(alert_issues),
            results_by_dataset=results,
        )

    def _check_dataset(
        self,
        *,
        dataset: str,
        trade_date: str,
        market_wide: bool,
    ) -> tuple[QualityBatchDatasetResult, tuple[DQIssue, ...]]:
        lake_key = _DATASET_TO_LAKE_KEY.get(dataset, dataset)
        store = self._lake_market.catalog_store
        target_day = date.fromisoformat(trade_date)
        try:
            watermark = store.get_watermark(lake_key)
            anomalies = [
                row
                for row in store.list_dq_anomalies(dataset_key=lake_key, limit=200)
                if row.disposition in {"open", "quarantined"}
                and (row.trade_date is None or row.trade_date == target_day)
            ]
            l3_result = self._patrol.check_dataset(
                dataset=dataset,
                trade_date=trade_date,
                asset_class=quality_asset_class(dataset),
                market_wide=market_wide,
            )
            for issue in l3_result.issues:
                store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=lake_key,
                        severity=(
                            "L1_REJECT_WRITE"
                            if issue.severity.value == "error"
                            else "L3_DEGRADE_WITH_BADGE"
                        ),
                        rule_code=issue.rule_name,
                        reason=issue.message,
                        trade_date=target_day,
                        disposition="open",
                    )
                )
        except (
            AppProcessError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ) as error:
            logger.warning(
                "dq_batch_known_error",
                event="dq_batch_error",
                dataset=dataset,
                error_type=type(error).__name__,
                error=str(error),
            )
            return self._error_result(error), ()
        except Exception as error:
            logger.exception(
                "dq_batch_unknown_error",
                event="dq_batch_error",
                dataset=dataset,
                error_type=type(error).__name__,
            )
            return self._error_result(error), ()

        wm_status = watermark.status if watermark is not None else "missing"
        evidence: dict[str, object] = {
            "dataset_key": lake_key,
            "watermark_status": wm_status,
            "latest_business_date": (
                watermark.latest_business_date.isoformat()
                if watermark is not None and watermark.latest_business_date is not None
                else None
            ),
            "lake_generation_id": (
                watermark.lake_generation_id if watermark is not None else 0
            ),
            "open_anomaly_count": len(anomalies),
        }
        quality_evidence: dict[str, object] = {
            "status": (
                "failed"
                if wm_status == "failed" or l3_result.passed is False
                else "passed"
                if wm_status == "ready" and not anomalies
                else "degraded"
            ),
            "dataset_key": lake_key,
            "anomalies": len(anomalies) + l3_result.issue_count,
        }
        passed = l3_result.passed
        l3_status: str | None = None
        result_error: str | None = None
        if not l3_result.applicable:
            l3_status = "not_applicable"
            passed = wm_status == "ready" and not anomalies
        else:
            l3_status = "failed" if l3_result.passed is False else "passed"
            if l3_result.passed is False:
                result_error = l3_result.error or "L3_CHECK_FAILED"
        if wm_status == "failed":
            passed = False
            result_error = (
                result_error
                or (watermark.degraded_reason if watermark is not None else None)
                or "LAKE_WATERMARK_FAILED"
            )

        return (
            QualityBatchDatasetResult(
                passed=passed,
                issue_count=l3_result.issue_count + len(anomalies),
                alert_count=l3_result.alert_count,
                l3_status=l3_status,
                quality_evidence=quality_evidence,
                evidence=evidence,
                error=result_error,
            ),
            l3_result.issues,
        )

    def _send_batch_alert(
        self,
        trade_date: str,
        issues: tuple[DQIssue, ...],
    ) -> None:
        try:
            self._alert_manager.send_alert(
                template="dq_failure",
                context={
                    "dataset": "batch",
                    "trade_date": trade_date,
                    "failed_rules": [issue.rule_name for issue in issues],
                    "error_count": len(issues),
                },
                level=NotificationLevel.ERROR,
            )
        except Exception as error:
            logger.exception(
                "Failed to send DQ alert via AlertManager",
                event="dq_alert_failed",
                error=str(error),
            )

    @staticmethod
    def _error_result(error: Exception) -> QualityBatchDatasetResult:
        return QualityBatchDatasetResult(
            passed=False,
            issue_count=0,
            alert_count=0,
            error=f"{type(error).__name__}: {error}",
        )

    def _resolve_trade_date(self, trade_date: str | None) -> str:
        if trade_date is not None:
            return trade_date
        latest = self._lake_market.latest_business_date("eq_bar_daily")
        if latest is not None:
            return latest.isoformat()
        resolved = self._metadata.get_last_trading_day()
        if resolved is None:
            raise AppProcessError("Failed to resolve trade_date", field="trade_date")
        return resolved
