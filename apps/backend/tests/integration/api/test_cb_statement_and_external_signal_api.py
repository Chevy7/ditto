"""ASGI /api/v1 integration tests for Stage S4C CB statements & signal whitelist."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import CBProfileRow, InstrumentMasterRow
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def s4c_api_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Path]]:
    """Isolated FastAPI ASGI client backed by real reference & workstation SQLite."""
    state_root = tmp_path / "ditto-s4c-state"
    config_root = tmp_path / "ditto-s4c-config"
    cache_root = tmp_path / "ditto-s4c-cache"
    logs_root = tmp_path / "ditto-s4c-logs"
    for p in (state_root, config_root, cache_root, logs_root):
        p.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("DITTO_LOG_DIR", str(logs_root))
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS", raising=False)
    monkeypatch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(state_root / "workstation" / "workstation.sqlite"),
    )
    monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "http://127.0.0.1:9/disabled")

    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                ts_code="110099.SH",
                ticker="110099",
                name="茅台转债",
                asset_class="cb",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
        ]
    )
    ref_store.upsert_cb_profiles(
        [
            CBProfileRow(
                instrument_id=5001,
                underlying_instrument_id=101,
                convert_start_date=date(2025, 1, 1),
                initial_convert_price=10.0,
            )
        ]
    )

    container = make_async_app_container()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await container.close()

    app = create_openapi_app(include_debug=False)
    app.router.lifespan_context = _lifespan
    setup_dishka(container=container, app=app)
    app.state.runtime_paths = RuntimePaths(
        config_root=config_root,
        state_root=state_root,
        cache_root=cache_root,
    )
    app.state.runtime_initialized = True

    with TestClient(app) as client:
        yield client, state_root


@pytest.mark.integration
def test_s4c_asgi_cb_statement_dedup_and_external_signal_whitelist(
    s4c_api_env: tuple[TestClient, Path],
    tmp_path: Path,
) -> None:
    """Verify Seam 2 over HTTP: CB statement dedup/transfer & path whitelist."""
    client, state_root = s4c_api_env

    # 1. Create a MANUAL account over /api/v1/portfolio/accounts
    create_resp = client.post(
        "/api/v1/portfolio/accounts",
        json={
            "account_id": "acct-s4c-api",
            "name": "S4C Manual",
            "opened_at": "2025-05-01T00:00:00Z",
            "currency": "CNY",
        },
        headers={"Idempotency-Key": "create-acct-s4c-api"},
    )
    assert create_resp.status_code in {200, 201}, create_resp.text

    ths_tsv = "\n".join(
        [
            "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
            "2025-05-05\t\t\t银证转入\t0\t0\t100000.00\t0\t0\tDEP-1",
            "2025-05-06\t110099.SH\t茅台转债\t证券买入\t100\t120.00\t12000.00\t5.00\t0.00\tHT-1",
            "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tHT-2",
            "2025-05-12\t600519.SH\t贵州茅台\t可转债转股\t1200\t0\t0\t0\t0\tHT-2",
        ]
    )

    # 2. Preview CB statement import
    prev1 = client.post(
        "/api/v1/portfolio/accounts/acct-s4c-api/statement-imports/preview",
        json={"csv_text": ths_tsv, "parser_format": "tonghuashun"},
    )
    assert prev1.status_code == 200, prev1.text
    p1_data = prev1.json()["data"]
    assert p1_data["can_commit"] is True
    assert p1_data["new_count"] == 4
    assert p1_data["duplicate_count"] == 0

    # 3. Commit CB statement import
    imp1 = client.post(
        "/api/v1/portfolio/accounts/acct-s4c-api/import-csv",
        json={"csv_text": ths_tsv, "parser_format": "tonghuashun"},
        headers={"Idempotency-Key": "s4c-import-batch-1"},
    )
    assert imp1.status_code in {200, 201}, imp1.text
    assert imp1.json()["data"]["imported_count"] == 4

    # 4. Overlapping re-import preview & commit skips 100% idempotently
    prev2 = client.post(
        "/api/v1/portfolio/accounts/acct-s4c-api/statement-imports/preview",
        json={"csv_text": ths_tsv, "parser_format": "tonghuashun"},
    )
    assert prev2.status_code == 200, prev2.text
    p2_data = prev2.json()["data"]
    assert p2_data["new_count"] == 0
    assert p2_data["duplicate_count"] == 4

    imp2 = client.post(
        "/api/v1/portfolio/accounts/acct-s4c-api/import-csv",
        json={"csv_text": ths_tsv, "parser_format": "tonghuashun"},
        headers={"Idempotency-Key": "s4c-import-batch-2"},
    )
    assert imp2.status_code in {200, 201}, imp2.text
    assert imp2.json()["data"]["imported_count"] == 0
    assert imp2.json()["data"]["replayed_count"] == 4

    # 5. External signal registration rejects outside-whitelist path over HTTP
    outside_csv = tmp_path / "outside_escape.csv"
    outside_csv.write_text(
        "trade_date,instrument_id,alpha_score\n2025-05-06,101,0.5\n",
        encoding="utf-8",
    )
    rej = client.post(
        "/api/v1/research/external-signals",
        json={
            "signal_name": "escape_sig",
            "file_path": str(outside_csv),
            "asset_class": "stock",
        },
    )
    assert rej.status_code == 422, rej.text
    assert "EXTERNAL_SIGNAL_PATH_NOT_ALLOWED" in rej.text

    # 6. File inside <state_root>/external_signals succeeds over HTTP
    ext_dir = state_root / "external_signals"
    ext_dir.mkdir(parents=True, exist_ok=True)
    good_csv = ext_dir / "allowed_alpha.csv"
    good_csv.write_text(
        "trade_date,instrument_id,alpha_score\n2025-05-06,101,0.5\n",
        encoding="utf-8",
    )
    ok = client.post(
        "/api/v1/research/external-signals",
        json={
            "signal_name": "allowed_sig",
            "file_path": str(good_csv),
            "asset_class": "stock",
        },
    )
    assert ok.status_code in {200, 201}, ok.text
    assert ok.json()["data"]["signal_name"] == "allowed_sig"
