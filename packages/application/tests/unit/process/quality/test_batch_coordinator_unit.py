"""Quality batch coordinator application-boundary tests (Data Layer v2)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from ditto_application.processes.quality.batch import QualityBatchCoordinator
from ditto_application.processes.quality.batch_policy import quality_asset_class
from ditto_application.processes.quality.types import (
    L3CheckResult,
    QualityBatchDatasetResult,
    QualityBatchRequest,
    QualityBatchResult,
)
from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader


def _lake_market(tmp_path: Path) -> tuple[LakeCatalogStore, LakeMarketReader]:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    query_svc = LakeQueryService(cache=cache, reference_store=ref_store)
    return cat_store, LakeMarketReader(
        lake_query=query_svc, reference_store=ref_store, catalog_store=cat_store
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("dataset", "expected"),
    [("fx_daily", "fx"), ("commodity_daily", "commodity")],
)
def test_quality_batch_policy_routes_experimental_market_datasets(
    dataset: str,
    expected: str,
) -> None:
    assert quality_asset_class(dataset) == expected


@pytest.mark.unit
def test_batch_coordinator_resolves_defaults_and_last_trading_day(
    tmp_path: Path,
) -> None:
    _store, lake_market = _lake_market(tmp_path)
    patrol = MagicMock()
    patrol.check_dataset.side_effect = lambda **kwargs: L3CheckResult(
        dataset=kwargs["dataset"],
        trade_date=kwargs["trade_date"],
        passed=None,
        issue_count=0,
        applicable=False,
    )
    metadata = MagicMock()
    metadata.get_last_trading_day.return_value = "2026-07-16"
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=metadata,
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(QualityBatchRequest())

    assert result.trade_date == "2026-07-16"
    assert result.datasets_checked
    assert tuple(result.results_by_dataset) == result.datasets_checked
    assert all(
        item.l3_status == "not_applicable"
        for item in result.results_by_dataset.values()
    )
    metadata.get_last_trading_day.assert_called_once_with()


@pytest.mark.unit
def test_batch_coordinator_preserves_explicit_empty_dataset_selection(
    tmp_path: Path,
) -> None:
    _store, lake_market = _lake_market(tmp_path)
    patrol = MagicMock()
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(QualityBatchRequest(trade_date="2026-07-16", datasets=()))

    assert result.datasets_checked == ()
    patrol.check_dataset.assert_not_called()


@pytest.mark.unit
def test_batch_coordinator_marks_failed_watermark_and_open_anomalies(
    tmp_path: Path,
) -> None:
    store, lake_market = _lake_market(tmp_path)
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_bars_daily",
            partition_key="2026",
            wave="wave_1",
            latest_business_date=date(2026, 7, 16),
            row_count=5_000,
            checksum_sha256="a" * 64,
            status="failed",
            degraded_reason="upstream_timeout",
        )
    )
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bars_daily",
            severity="L2_QUARANTINE_ROW",
            rule_code="adj_jump",
            reason="suspect adj jump",
            trade_date=date(2026, 7, 16),
            disposition="quarantined",
        )
    )
    patrol = MagicMock()
    patrol.check_dataset.return_value = L3CheckResult(
        dataset="stock_daily",
        trade_date="2026-07-16",
        passed=True,
        issue_count=0,
        applicable=True,
    )
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(
        QualityBatchRequest(
            trade_date="2026-07-16",
            datasets=("stock_daily",),
        )
    )

    row = result.results_by_dataset["stock_daily"]
    assert row.passed is False
    assert row.error == "upstream_timeout"
    assert row.issue_count == 1
    assert row.evidence is not None
    assert row.evidence["watermark_status"] == "failed"
    assert row.evidence["open_anomaly_count"] == 1


@pytest.mark.unit
def test_batch_coordinator_returns_normalized_evidence_and_l3_status(
    tmp_path: Path,
) -> None:
    store, lake_market = _lake_market(tmp_path)
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_valuation_daily",
            partition_key="2026",
            wave="wave_1",
            latest_business_date=date(2026, 7, 16),
            row_count=5_000,
            checksum_sha256="b" * 64,
            status="ready",
        )
    )
    patrol = MagicMock()
    patrol.check_dataset.return_value = L3CheckResult(
        dataset="valuation_metrics",
        trade_date="2026-07-16",
        passed=None,
        issue_count=0,
        applicable=False,
    )
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(
        QualityBatchRequest(
            trade_date="2026-07-16",
            datasets=("valuation_metrics",),
        )
    )

    row = result.results_by_dataset["valuation_metrics"]
    assert row.passed is True
    assert row.l3_status == "not_applicable"
    assert row.quality_evidence == {
        "status": "passed",
        "dataset_key": "eq_valuation_daily",
        "anomalies": 0,
    }
    assert row.evidence == {
        "dataset_key": "eq_valuation_daily",
        "watermark_status": "ready",
        "latest_business_date": "2026-07-16",
        "lake_generation_id": 1,
        "open_anomaly_count": 0,
    }


@pytest.mark.unit
def test_batch_coordinator_records_dataset_exception_without_aborting_batch(
    tmp_path: Path,
) -> None:
    _store, lake_market = _lake_market(tmp_path)
    patrol = MagicMock()
    patrol.check_dataset.side_effect = [
        RuntimeError("broken reader"),
        L3CheckResult(
            dataset="etf_daily",
            trade_date="2026-07-16",
            passed=True,
            issue_count=0,
        ),
    ]
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(
        QualityBatchRequest(
            trade_date="2026-07-16",
            datasets=("stock_daily", "etf_daily"),
        )
    )

    assert result.results_by_dataset["stock_daily"].error == (
        "RuntimeError: broken reader"
    )
    assert result.results_by_dataset["stock_daily"].passed is False
    assert result.results_by_dataset["etf_daily"].passed is True


@pytest.mark.unit
def test_batch_coordinator_exposes_typed_error_for_unknown_dataset(
    tmp_path: Path,
) -> None:
    _store, lake_market = _lake_market(tmp_path)
    patrol = MagicMock()
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(
        QualityBatchRequest(
            trade_date="2026-07-16",
            datasets=("unknown_dataset",),
        )
    )

    row = result.results_by_dataset["unknown_dataset"]
    assert row.passed is False
    assert row.error == "AppProcessError: Unknown dataset: unknown_dataset"
    patrol.check_dataset.assert_not_called()


@pytest.mark.unit
def test_quality_batch_result_serializes_transport_shape_without_null_optionals() -> (
    None
):
    result = QualityBatchResult(
        trade_date="2026-07-16",
        datasets_checked=("stock_daily",),
        total_issues=0,
        alert_count=0,
        results_by_dataset={
            "stock_daily": QualityBatchDatasetResult(
                passed=True,
                issue_count=0,
                alert_count=0,
            )
        },
    )

    assert result.to_dict() == {
        "trade_date": "2026-07-16",
        "datasets_checked": ["stock_daily"],
        "total_issues": 0,
        "alert_count": 0,
        "results_by_dataset": {
            "stock_daily": {
                "passed": True,
                "issue_count": 0,
                "alert_count": 0,
            }
        },
    }


@pytest.mark.unit
def test_batch_coordinator_sends_one_batch_alert_for_alert_severity_issues(
    tmp_path: Path,
) -> None:
    store, lake_market = _lake_market(tmp_path)
    issue = MagicMock()
    issue.rule_name = "price_outlier"
    issue.message = "close outlier"
    issue.severity.value = "alert"
    patrol = MagicMock()
    patrol.check_dataset.return_value = L3CheckResult(
        dataset="stock_daily",
        trade_date="2026-07-16",
        passed=False,
        issue_count=1,
        alert_count=1,
        issues=(issue,),
    )
    alert_manager = MagicMock()
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=alert_manager,
    )

    result = coordinator.run(
        QualityBatchRequest(
            trade_date="2026-07-16",
            datasets=("stock_daily",),
        )
    )

    assert result.total_issues == 1
    assert result.alert_count == 1
    alert_manager.send_alert.assert_called_once()
    assert alert_manager.send_alert.call_args.kwargs["context"] == {
        "dataset": "batch",
        "trade_date": "2026-07-16",
        "failed_rules": ["price_outlier"],
        "error_count": 1,
    }
    anomalies = store.list_dq_anomalies(dataset_key="eq_bars_daily")
    assert len(anomalies) == 1
    assert anomalies[0].rule_code == "price_outlier"


@pytest.mark.unit
def test_valid_watermark_still_fails_when_l3_fails(tmp_path: Path) -> None:
    store, lake_market = _lake_market(tmp_path)
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_bars_daily",
            partition_key="2026",
            wave="wave_1",
            latest_business_date=date(2026, 7, 16),
            row_count=5_000,
            checksum_sha256="c" * 64,
            status="ready",
        )
    )
    patrol = MagicMock()
    patrol.check_dataset.return_value = L3CheckResult(
        dataset="stock_daily",
        trade_date="2026-07-16",
        passed=False,
        issue_count=1,
        error="L3_DATA_INVALID",
    )
    coordinator = QualityBatchCoordinator(
        patrol=patrol,
        metadata=MagicMock(),
        lake_market=lake_market,
        alert_manager=MagicMock(),
    )

    result = coordinator.run(
        QualityBatchRequest(
            trade_date="2026-07-16",
            datasets=("stock_daily",),
            market_wide=True,
        )
    )

    row = result.results_by_dataset["stock_daily"]
    assert row.passed is False
    assert row.error == "L3_DATA_INVALID"
    assert row.l3_status == "failed"
    patrol.check_dataset.assert_called_once_with(
        dataset="stock_daily",
        trade_date="2026-07-16",
        asset_class="stock",
        market_wide=True,
    )
