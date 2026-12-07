"""回测报告响应带引擎版本（local-144）。

报告路由用 ``BacktestReportResponse.model_validate(report)`` 读已保存的
``backtest_report.json``；新报告带版本，旧报告没有该字段时读成空。真实路由上的
读数另由 ``tests/system/backtest-historical-request.spec.ts`` 核对。
"""

from __future__ import annotations

from ditto_apps.models.backtest import BacktestReportResponse


def test_engine_version_round_trips_and_old_reports_read_none() -> None:
    assert (
        BacktestReportResponse.model_validate(
            {"run_id": "run-1", "engine_version": "0.2.0"}
        ).engine_version
        == "0.2.0"
    )
    assert (
        BacktestReportResponse.model_validate({"run_id": "run-1"}).engine_version
        is None
    )
