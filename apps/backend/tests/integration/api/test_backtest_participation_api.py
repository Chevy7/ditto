"""Real SQLite/Parquet evidence through the HTTP summary and bounded page routes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.backtest import (
    BacktestQueryEvidence,
    BacktestQueryFacade,
)
from ditto_application.queries.backtest_trade import BacktestTradeQueryFacade
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.run import RunReadModel
from ditto_apps.api.routes.backtest_query_routes import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_platform.foundation import SQLitePool
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import save_participation_file
from ditto_strategy.services.backtest_artifact_reader import (
    BacktestArtifactReader,
)
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_run_store import (
    SQLiteStrategyRunReader,
    SQLiteStrategyRunWriter,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)

_PROVIDER_RECEIPT = {
    "dataset": "stock_daily",
    "source": "tushare",
    "snapshot_id": "source:empty-stock-daily",
    "checksum": "e" * 64,
    "request_start": "2026-11-16",
    "request_end": "2026-11-16",
    "received_at": "2026-11-17T00:00:00+00:00",
    "observed_at": "2026-11-17T00:00:00+00:00",
    "rows": 0,
    "verified": True,
    "snapshot_layer": "verified_empty_provider_observation",
    "source_ticker": "601083.SH",
    "canonical_checksum": "d" * 64,
}
_FACTOR_RECEIPT = {
    **_PROVIDER_RECEIPT,
    "dataset": "adj_factor",
    "snapshot_id": "source:retained-factor",
    "rows": 2,
    "snapshot_layer": None,
}
_EARLY_RIGHTS_RECEIPT = {
    "dataset": "reconstructed_paid_rights",
    "source": "fuyao",
    "snapshot_id": "snapshot:fuyao:adjustment_events:sha256:" + "b" * 64,
    "checksum": "b" * 64,
    "received_at": _PROVIDER_RECEIPT["received_at"],
    "observed_at": _PROVIDER_RECEIPT["observed_at"],
    "verified": True,
}
_ISSUER_NOTICE = {
    "dataset": "dividend",
    "source": "cninfo:issuer-disclosure",
    "snapshot_id": "source:issuer-notice",
    "checksum": "f" * 64,
    "received_at": "2026-11-17T00:00:00+00:00",
    "observed_at": "2026-11-17T00:00:00+00:00",
    "verified": True,
    "notice_url": "https://example.test/notice.pdf",
    "knowledge_date": "2026-11-13",
    "source_ticker": "601083.SH",
    "treatment": "nonholder_capital_increase",
    "ordinary_holder_share_ratio": 0.0,
}


def _assert_revocation_visible(client, fx, version_id, artifacts, saved):
    assert saved["data_version_id"] == version_id
    assert saved["input_status"] == "ready"
    fail_lake_dataset(fx, "eq_bar_daily")
    restricted = client.get("/api/v1/backtests/runs/bounded/request").json()["data"]
    assert restricted["input_status"] == "restricted"
    assert "watermark unavailable" in restricted["reason"]
    assert "watermark unavailable" in restricted["limitations"][-1]
    original = artifacts.get_artifact("bounded:historical_inputs")
    assert original is not None
    assert original.metadata["input_status"] == "ready"


def _assert_source_evidence(saved):
    assert "participation" not in saved
    assert len(saved["sources"]) == 2
    for row, expected in zip(
        saved["sources"], (_PROVIDER_RECEIPT, _FACTOR_RECEIPT), strict=True
    ):
        assert {key: row[key] for key in expected} == expected
        assert "suspension_valuation_factor_overlap" not in row
    assert any(
        _EARLY_RIGHTS_RECEIPT["snapshot_id"] in note for note in saved["limitations"]
    )
    assert len(saved["issuer_notices"]) == 1
    assert {
        key: saved["issuer_notices"][0][key] for key in _ISSUER_NOTICE
    } == _ISSUER_NOTICE
    assert "rows" not in saved["issuer_notices"][0]
    (coverage,) = saved["financial_coverage"]
    assert coverage["candidate_count"] == 203
    assert coverage["eligible_candidate_count"] == 192
    assert coverage["statement_qualification"] == ["ROE 同报告期 123/203"]


def _assert_completed_missing_report(
    client: TestClient, runs: StrategyRunLifecycleStore
) -> None:
    run_id = "77ce20b4"
    runs.create_run(
        run_id,
        "seed_stock_selection_rotation",
        strategy_version="1",
        config_json='{"start_date":"2014-01-02","end_date":"2026-10-16"}',
    )
    runs.mark_running(run_id)
    runs.mark_completed(run_id)
    run_url = f"/api/v1/backtests/runs/{run_id}"
    detail = client.get(run_url).json()["data"]
    assert detail["frequency_issue"] == "monthly"
    assert detail["report_state"] == "missing"
    listing = client.get("/api/v1/backtests/runs").json()["data"]
    assert any(item == detail for item in listing)
    legacy = client.get(f"{run_url}/nav")
    assert legacy.status_code == 200
    assert legacy.json()["data"] == []
    updated = client.get(f"{run_url}/nav", params={"require_report": "true"})
    assert updated.status_code == 404


@pytest.fixture
def backtest_catalog(tmp_path):
    pool = SQLitePool(str(tmp_path / "runs.sqlite"))
    try:
        writer = SQLiteStrategyRunWriter(pool)
        writer.init_schema()
        runs = StrategyRunLifecycleStore(SQLiteStrategyRunReader(pool), writer)
        artifacts_writer = SQLiteStrategyArtifactWriter(pool)
        artifacts_writer.init_schema()
        artifacts = StrategyArtifactService(
            SQLiteStrategyArtifactReader(pool), artifacts_writer
        )
        yield pool, runs, artifacts
    finally:
        pool.close()


def test_saved_request_summary_and_verified_pages(tmp_path, backtest_catalog):
    pool, runs, artifacts = backtest_catalog
    runs.create_run("bounded", "strategy", config_json='{"start_date":"2026-11-16"}')
    # Reverse the input order: pages must still be stable and complete.
    frame = pl.DataFrame({"instrument_id": range(203, 0, -1)}).with_columns(
        pl.col("instrument_id").cast(pl.String).alias("symbol"),
        pl.lit("2026-11-16").alias("trade_date"),
        pl.lit("eligible").alias("status"),
        pl.lit(60).alias("warmup_available"),
        pl.lit(5).alias("warmup_required"),
        pl.lit(True).alias("evaluated"),
    )
    evidence = tmp_path / "evidence"
    entry = save_participation_file(evidence, frame)
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id="bounded:daily_participation",
            strategy_id="strategy",
            run_id="bounded",
            artifact_type=ArtifactKind.DAILY_PARTICIPATION,
            file_path=str(evidence),
            metadata={"evidence_files": {"participation": entry}},
        )
    )
    fx = build_lake_fixture(tmp_path, name="backtest_lake")
    seed_weekday_calendar(fx.reference_store, date(2026, 11, 1), date(2026, 11, 30))
    seed_instruments(fx.reference_store, [1], asset_class="stock")
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 11, 16)],
                "close": [10.0],
            }
        ),
    )
    version_id = fx.lake_market.version_id("eq_bar_daily")
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id="bounded:historical_inputs",
            strategy_id="strategy",
            run_id="bounded",
            artifact_type=ArtifactKind.HISTORICAL_INPUTS,
            file_path=str(evidence),
            metadata={
                "data_version_id": version_id,
                "input_status": "ready",
                "limitations": ["synthetic"],
                "sources": [
                    _ISSUER_NOTICE,
                    _PROVIDER_RECEIPT,
                    {
                        **_FACTOR_RECEIPT,
                        "suspension_valuation_recovered_dates": ["2026-11-16"],
                        "suspension_valuation_factor_overlap": {
                            "same_payload_factor": 1.0
                        },
                    },
                    _EARLY_RIGHTS_RECEIPT,
                ],
                "financial_coverage": [
                    {
                        "decision_date": "2026-11-16",
                        "knowledge_cutoff": "2026-11-15",
                        "candidate_count": 203,
                        "eligible_candidate_count": 192,
                        "common_count": 109,
                        "statement_qualification": ["ROE 同报告期 123/203"],
                    }
                ],
            },
        )
    )
    with _readback_client(pool, runs, artifacts, lake_market=fx.lake_market) as client:
        _assert_completed_missing_report(client, runs)
        _assert_corrupt_report_and_misindexed_participation_are_rejected(
            client, runs, artifacts, tmp_path
        )
        summary_response = client.get("/api/v1/backtests/runs/bounded/request")
        assert summary_response.status_code == 200, summary_response.text
        saved = summary_response.json()["data"]
        assert saved["participation_summary"]["rows"] == 203
        assert len(summary_response.content) < 3000
        _assert_source_evidence(saved)
        identity = saved["participation_summary"]["identity"]
        _assert_revocation_visible(client, fx, version_id, artifacts, saved)
        rows = []
        for offset in (0, 100, 200):
            response = client.get(
                "/api/v1/backtests/runs/bounded/participation",
                params={
                    "identity": identity,
                    "offset": offset,
                    "limit": 100,
                    "trade_date": "2026-11-16",
                    "status": "eligible",
                },
            )
            assert response.status_code == 200, response.text
            page = response.json()["data"]
            assert page["total"] == 203
            rows.extend(page["items"])
        assert [row["instrument_id"] for row in rows] == list(range(1, 204))
        invalid = client.get(
            "/api/v1/backtests/runs/bounded/participation",
            params={
                "identity": identity,
                "limit": 501,
            },
        )
        assert invalid.status_code == 422
        swapped = client.get(
            "/api/v1/backtests/runs/bounded/participation",
            params={
                "identity": "0" * 64,
            },
        )
        assert swapped.status_code >= 400
        _assert_request_readable_without_participation(
            client, evidence, identity, version_id
        )


@contextmanager
def _readback_client(
    pool: SQLitePool,
    runs: StrategyRunLifecycleStore,
    artifacts: StrategyArtifactService,
    *,
    lake_market: LakeMarketReader | None = None,
    market: MarketQueryFacade | None = None,
) -> Generator[TestClient]:
    facade = BacktestQueryFacade(
        BacktestTradeQueryFacade(artifacts),
        RunReadModel(runs),
        ExecutionAuditService(pool),
        artifacts,
        BacktestArtifactReader(),
        market=market,
        evidence=BacktestQueryEvidence(lake_market=lake_market),
    )

    class QueryProvider(Provider):
        scope = Scope.APP

        @provide
        def query(self) -> BacktestQueryFacade:
            return facade

    container = make_async_container(QueryProvider())
    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(router, prefix="/api/v1/backtests")
    setup_dishka(container, app)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        asyncio.run(container.close())


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_reopened_report_discloses_verified_sessions(
    tmp_path, backtest_catalog, status
):
    pool, runs, artifacts = backtest_catalog
    runs.create_run(
        "coverage",
        "strategy",
        config_json=json.dumps(
            {
                "start_date": "2026-11-15",
                "end_date": "2026-11-20",
                "effective_start_date": "2026-11-16",
                "effective_end_date": "2026-11-20",
                "data_version_id": "a" * 64,
                "decision_dates": ["2026-11-16", "2026-11-19"],
                "planned_trading_days": 5,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )
    runs.mark_running("coverage")
    if status == "failed":
        runs.mark_failed("coverage", "Held valuation unavailable on 2026-11-18")
    else:
        runs.mark_completed("coverage")
    end = 17 if status == "failed" else 20
    days = [date(2026, 11, day).isoformat() for day in range(16, end + 1)]
    nav = tmp_path / "nav.parquet"
    pl.DataFrame({"trade_date": days, "nav": [100.0] * len(days)}).write_parquet(nav)
    report = tmp_path / "backtest_report.json"
    report.write_bytes(
        json.dumps(
            {
                "run_id": "coverage",
                "period": {"start": days[0], "end": days[-1]},
                "initial_cash": 100.0,
                "strategy_decision_dates": ["2026-11-16"],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id="artifact-coverage",
            strategy_id="strategy",
            run_id="coverage",
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(tmp_path),
            metadata={
                "report_files": {
                    item.name: sha256(item.read_bytes()).hexdigest()
                    for item in (nav, report)
                },
            },
        )
    )
    with _readback_client(pool, runs, artifacts) as client:
        base = "/api/v1/backtests/runs/coverage"
        data = client.get(f"{base}/report").json()["data"]
        coverage = data["coverage"]
        assert coverage["requested_start_date"] == "2026-11-15"
        assert coverage["effective_start_date"] == days[0]
        assert coverage["actual_end_date"] == days[-1]
        assert coverage["planned_trading_days"] == 5
        assert coverage["completed_trading_days"] == len(days)
        assert coverage["planned_decisions"] == 2
        assert coverage["effective_decisions"] == 1
        assert coverage["data_version_id"] == "a" * 64
        assert coverage["warmup_sessions"] is None
        assert coverage["information_cutoff"] is None
        assert coverage["terminal_status"] == status
        assert bool(coverage["stop_reason"]) == (status == "failed")
        detail = client.get(base).json()["data"]
        assert detail["report_state"] == "available"


def _assert_request_readable_without_participation(
    client, evidence, identity, version_id
):
    path = evidence / "participation.parquet"
    path.write_bytes(b"tampered")
    for expected in ("checksum mismatch", "file is missing"):
        request = client.get("/api/v1/backtests/runs/bounded/request")
        assert request.status_code == 200, request.text
        original = request.json()["data"]
        assert original["start_date"] == "2026-11-16"
        assert original["data_version_id"] == version_id
        assert original["participation_summary"] is None
        assert "watermark unavailable" in original["reason"]
        assert any(expected in message for message in original["limitations"])
        rejected = client.get(
            "/api/v1/backtests/runs/bounded/participation",
            params={"identity": identity},
        )
        assert rejected.status_code >= 400
        path.unlink(missing_ok=True)


def _assert_corrupt_report_and_misindexed_participation_are_rejected(
    client: TestClient,
    runs: StrategyRunLifecycleStore,
    artifacts: StrategyArtifactService,
    directory: Path,
) -> None:
    run_id = "corrupt-report"
    runs.create_run(run_id, "strategy", config_json='{"start_date":"2026-11-16"}')
    runs.mark_running(run_id)
    runs.mark_completed(run_id)
    nav = directory / "nav.parquet"
    pl.DataFrame({"trade_date": ["2026-11-16"], "nav": [112.5]}).write_parquet(nav)
    (directory / "backtest_report.json").write_text('{"run_id":"corrupt-report"}')
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id="indexed-report",
            strategy_id="strategy",
            run_id=run_id,
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(directory),
            metadata={
                "report_files": {
                    "backtest_report.json": "0" * 64,
                    nav.name: sha256(nav.read_bytes()).hexdigest(),
                },
            },
        )
    )
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id=f"{run_id}:daily_participation",
            strategy_id="strategy",
            run_id="bounded",
            artifact_type=ArtifactKind.DAILY_PARTICIPATION,
            file_path=str(directory),
        )
    )
    url = f"/api/v1/backtests/runs/{run_id}"
    assert client.get(url).json()["data"]["report_state"] == "missing"
    assert client.get(f"{url}/report").status_code == 404
    assert (
        client.get(f"{url}/nav", params={"require_report": "true"}).status_code == 404
    )
    assert client.get(f"{url}/nav").json()["data"][0]["nav"] == 112.5
    saved = client.get(f"{url}/request").json()["data"]
    assert saved["start_date"] == "2026-11-16"
    assert saved["participation_summary"] is None
    assert any("evidence identity is invalid" in text for text in saved["limitations"])
    assert (
        client.get(f"{url}/participation", params={"identity": "0" * 64}).status_code
        == 400
    )
    assert (
        client.get(
            "/api/v1/backtests/runs/unknown/nav", params={"require_report": "true"}
        ).status_code
        == 404
    )
    for offset, size in ((0, 1), (1, 1), (2, 0), (1 << 63, 0)):
        response = client.get(
            "/api/v1/backtests/runs",
            params={"strategy_id": "strategy", "limit": 1, "offset": offset},
        )
        assert response.status_code == 200, response.text
        page = response.json()
        assert len(page["data"]) == size
        assert page["pagination"]["total"] == 2
        assert page["pagination"]["offset"] == offset

    legacy = "corrupt-legacy-report"
    runs.create_run(legacy, "another-strategy")
    runs.mark_running(legacy)
    runs.mark_completed(legacy)
    legacy_dir = directory / legacy
    legacy_dir.mkdir()
    (legacy_dir / "backtest_report.json").write_text("{bad")
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id="legacy-no-digest",
            strategy_id="another-strategy",
            run_id=legacy,
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(legacy_dir),
        )
    )
    legacy_url = f"/api/v1/backtests/runs/{legacy}"
    assert client.get(legacy_url).json()["data"]["report_state"] == "missing"
    assert client.get(f"{legacy_url}/report").status_code == 404
    assert (
        client.get(f"{legacy_url}/nav", params={"require_report": "true"}).status_code
        == 404
    )


@pytest.mark.parametrize(
    "evidence",
    [
        "frozen",
        "empty",
        "legacy",
        "legacy_no_index",
        "legacy_promoted",
        "legacy_conflict",
        "verified_conflict",
        "promoted_no_curve",
        "missing_nav_digest",
        "missing_benchmark",
        "gap",
        "gap_with_complete_curve",
        "gap_wrong_id",
        "gap_explicit_none",
        "gap_derived_id",
    ],
)
def test_saved_nav_and_benchmark_evidence(tmp_path, backtest_catalog, evidence):
    pool, runs, artifacts = backtest_catalog
    config = {
        "legacy_no_index": "{}",
        "legacy_promoted": "{}",
        "promoted_no_curve": "{}",
        "gap_explicit_none": '{"benchmark_id":null}',
        "gap_derived_id": "{}",
        "gap_wrong_id": '{"benchmark_id":2000002}',
    }.get(evidence, '{"benchmark_id":2000001}')
    runs.create_run("saved", "strategy", config_json=config)
    runs.mark_running("saved")
    runs.mark_completed("saved")
    directory = tmp_path / "saved"
    directory.mkdir()
    report = directory / "backtest_report.json"
    report.write_bytes(
        json.dumps(
            {
                "run_id": "saved",
                "strategy_promotion": (
                    {"benchmark": 3000001}
                    if evidence
                    in (
                        "legacy_promoted",
                        "legacy_conflict",
                        "verified_conflict",
                        "promoted_no_curve",
                    )
                    else {"benchmark": 2000001}
                    if evidence == "frozen"
                    else {}
                ),
                **(
                    {
                        "benchmark_gap": {
                            "benchmark_id": 2000001,
                            "benchmark_ticker": "000300.SH",
                            "reason": "missing_benchmark_close",
                            "missing_dates": ["2026-11-17"],
                        }
                    }
                    if evidence.startswith("gap")
                    else {}
                ),
                "nav_series": None if evidence == "empty" else [100, 105],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    nav = directory / "nav.parquet"
    dates = ["2026-11-16", "2026-11-17"]
    if evidence != "empty":
        frame = pl.DataFrame({"trade_date": dates, "nav": [100.0, 105.0]})
        if evidence in {
            "frozen",
            "missing_nav_digest",
            "gap_with_complete_curve",
            "legacy_conflict",
            "verified_conflict",
        }:
            frame = frame.with_columns(pl.Series("benchmark_nav", [100.0, 110.0]))
        frame.write_parquet(nav)
    digests = {
        path.name: sha256(path.read_bytes()).hexdigest() for path in directory.iterdir()
    }
    if evidence == "missing_nav_digest":
        del digests[nav.name]
    artifacts.save_artifact(
        StrategyArtifactRecord(
            artifact_id="artifact-saved",
            strategy_id="strategy",
            run_id="saved",
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(directory),
            metadata={} if evidence.startswith("legacy") else {"report_files": digests},
        )
    )
    market = Mock(spec=MarketQueryFacade)
    market.find_bars.return_value = pl.DataFrame(
        {"trade_date": dates, "close": [100, 150]}
    )
    with _readback_client(pool, runs, artifacts, market=market) as client:
        _assert_saved_report_readback(client, nav, evidence)
        # The live market could supply 100 -> 150. It is not evidence of
        # the archived run, even when the legacy report has no digest.
        market.find_bars.assert_not_called()
        if evidence == "gap_derived_id":
            report.write_bytes(b"corrupt")
            broken = client.get("/api/v1/backtests/runs/saved/benchmark")
            assert broken.status_code == 400
            assert "stored backtest report" in broken.json()["detail"]


def _assert_saved_report_readback(client: TestClient, nav: Path, evidence: str) -> None:
    url = "/api/v1/backtests/runs/saved"
    if evidence.endswith("_conflict"):
        for endpoint in ("report", "benchmark", "nav?require_report=true"):
            response = client.get(f"{url}/{endpoint}")
            assert response.status_code == 400, (endpoint, response.text)
            assert "identity" in response.json()["detail"]
        detail = client.get(url)
        assert detail.status_code == 200, detail.text
        assert detail.json()["data"]["report_state"] == "missing"
        assert detail.json()["data"]["report_availability"] == "identity_mismatch"
        return
    if evidence in {
        "promoted_no_curve",
        "gap_wrong_id",
        "gap_explicit_none",
        "gap_with_complete_curve",
        "missing_benchmark",
    }:
        for endpoint in ("report", "benchmark"):
            response = client.get(f"{url}/{endpoint}")
            assert response.status_code == 400, response.text
            assert "stored backtest benchmark" in response.json()["detail"]
        return
    if evidence != "missing_nav_digest":
        assert client.get(f"{url}/report").status_code == 200
        nav_response = client.get(f"{url}/nav", params={"require_report": "true"})
        assert nav_response.status_code == 200
        if evidence == "empty":
            assert nav_response.json()["data"] == []
        benchmark = client.get(f"{url}/benchmark")
        if evidence.startswith("legacy"):
            status = client.get(f"{url}/report").json()["data"]["benchmark_status"]
            if evidence == "legacy_no_index":
                assert status == "not_configured"
                assert benchmark.status_code == 404
                return
            assert status == "unavailable"
        if evidence.startswith("gap"):
            archived = client.get(f"{url}/report").json()["data"]
            assert archived["benchmark_status"] == "unavailable"
            assert archived["benchmark_gap"]["missing_dates"] == ["2026-11-17"]
            assert archived["benchmark_gap"]["benchmark_instrument_id"] == 2000001
            assert archived["benchmark_gap"]["benchmark_code"] == "000300.SH"
            assert benchmark.status_code == 200
            assert benchmark.json()["data"]["navs"] == []
            assert benchmark.json()["data"]["benchmark_return"] is None
            return
        assert benchmark.status_code == 200
        assert (
            benchmark.json()["data"]["navs"]
            == {
                "frozen": [1.0, 1.1],
                "legacy": [],
                "legacy_promoted": [],
                "empty": [],
            }[evidence]
        )
        if evidence != "frozen":
            assert benchmark.json()["data"]["dates"] == []
            assert benchmark.json()["data"]["benchmark_return"] is None
            return
        assert benchmark.json()["data"]["dates"] == ["2026-11-16", "2026-11-17"]
        assert benchmark.json()["data"]["benchmark_return"] == pytest.approx(0.1)
        nav.write_bytes(b"corrupt")

    assert client.get(url).json()["data"]["report_state"] == "missing"
    for suffix in ("/report", "/nav?require_report=true", "/benchmark"):
        rejected = client.get(f"{url}{suffix}")
        assert rejected.status_code == 400, rejected.text
        assert "stored backtest NAV" in rejected.json()["detail"]
