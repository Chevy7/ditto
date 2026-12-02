"""Production ETF ingestion retains exact prices, rule declarations and identity."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import pytest
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_apps.jobs.eod_evidence import dataset_states_from_ingestion
from ditto_apps.jobs.tasks.dq_batch import run_dq_batch_check
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.ingestion import create_ingestion_bundle
from ditto_apps.registry.infra.init_providers import MetadataDbInitProvider
from ditto_data.catalog.provider_payload import (
    ProviderPayloadArtifact,
    ProviderPayloadReader,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.services.metadata_service import MetadataService
from ditto_data.sources.reference_config import (
    EtfReferenceConfigSource,
    get_default_etf_reference_config_path,
)
from ditto_execution.reality.ordinary_equity import CashEquityListing
from ditto_execution.reality.ordinary_etf import etf_rule_history
from ditto_kernel.identity import InstrumentId


@pytest.mark.pit
def test_broad_etf_declarations_cover_year_boundary_and_keep_historical_band() -> None:
    repo = Path(__file__).parents[5]
    facts = EtfReferenceConfigSource(
        get_default_etf_reference_config_path(repo)
    ).fetch_etf_reference()
    roster = {
        "159901.SZ": 0.10,
        "159902.SZ": 0.10,
        "159903.SZ": 0.10,
        "159915.SZ": 0.20,
        "159949.SZ": 0.20,
        "510050.SH": 0.10,
        "510180.SH": 0.10,
        "510210.SH": 0.10,
        "510290.SH": 0.10,
        "510300.SH": 0.10,
        "510500.SH": 0.10,
        "512100.SH": 0.10,
        "588000.SH": 0.20,
    }
    for iid, (ticker, band) in enumerate(roster.items(), 1):
        code, suffix = ticker.split(".")
        listing = CashEquityListing(
            InstrumentId(iid),
            code,
            "etf",
            {"SH": "SSE", "SZ": "SZSE"}[suffix],
            "2011-12-09" if code == "159915" else "2021-01-01",
            None,
        )
        declarations = facts.filter(pl.col("source_ticker") == ticker).to_dicts()
        # The 2027 date exercises rule validity using a simulated open session.
        for day in ("2026-12-31", "2027-01-04"):
            ((definition, rule, _),) = etf_rule_history(
                listing,
                facts=declarations,
                commission_rate=0.0003,
                start=day,
                end=day,
                trading_days=[day],
            )
            assert (
                definition.board_segment,
                definition.currency,
                definition.lot_size,
                definition.tick_size,
                rule.settlement_cycle,
                rule.price_limit_pct,
            ) == ("equity_etf", "CNY", 100, 0.001, 1, band), (ticker, day)
        if code == "159915":
            historical = etf_rule_history(
                listing,
                facts=declarations,
                commission_rate=0.0003,
                start="2020-08-21",
                end="2020-08-24",
                trading_days=["2020-08-21", "2020-08-24"],
            )
            assert [rule.price_limit_pct for _, rule, _ in historical] == [0.10, 0.20]


def _response(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    api = body["api_name"]
    if api == "trade_cal":
        start = datetime.strptime(body["params"]["start_date"], "%Y%m%d").date()
        end = datetime.strptime(body["params"]["end_date"], "%Y%m%d").date()
        days = [
            start + timedelta(days=offset) for offset in range((end - start).days + 1)
        ]
        fields = ["cal_date", "is_open"]
        rows = [[day.strftime("%Y%m%d"), int(day.weekday() < 5)] for day in days]
    elif api == "etf_basic":
        fields = [
            "ts_code",
            "csname",
            "list_date",
            "list_status",
            "index_code",
            "etf_type",
        ]
        rows = [["510300.SH", "沪深300", "20120528", "L", "000300.SH", "境内"]]
    elif api == "etf_limit":
        fields = ["ts_code", "trade_date", "up_limit", "down_limit"]
        rows = (
            [["510300.SH", "20260930", 4.84, 3.96]]
            if body["params"]["trade_date"] == "20260930"
            else []
        )
    elif api == "fund_daily":
        fields = [
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "vol",
            "amount",
            "pct_chg",
        ]
        rows = [
            [
                "510300.SH",
                "20260930",
                4.4,
                4.5,
                4.3,
                4.432,
                4.4,
                100000.0,
                44320.0,
                0.7273,
            ]
        ]
    else:
        raise AssertionError(f"unexpected provider call: {api}")
    return httpx.Response(
        200, json={"code": 0, "msg": None, "data": {"fields": fields, "items": rows}}
    )


@pytest.mark.integration
@pytest.mark.pit
def test_provider_inputs_preserve_prices_and_missing_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock,
) -> None:
    repo = Path(__file__).parents[5]
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(repo))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("TUSHARE_TOKEN", "recorded-provider-test")
    root = tmp_path / "state"
    root.mkdir()
    assert MetadataDbInitProvider().initialize(root).success
    respx_mock.post("http://api.tushare.pro").mock(side_effect=_response)
    with create_ingestion_bundle("tushare") as bundle:
        for dataset in ("calendar", "etf_basic", "etf_daily"):
            result = bundle.coordinator.ingest_date(dataset, "2026-09-30")
            assert result.status == "success", result
            if dataset == "etf_basic":
                assert result.quality_evidence is not None
                assert result.quality_evidence.status == "equivalent_constraints"
                assert result.quality_evidence.levels == ()
        repeat = bundle.coordinator.ingest_date("etf_basic", "2026-09-30")
        assert repeat.status == "skipped"
        assert repeat.quality_evidence is not None
        assert repeat.quality_evidence.status == "equivalent_constraints"
        assert (
            bundle.coordinator.ingest_date("etf_daily", "2026-09-30").status
            == "skipped"
        )

    inputs = {"etf_basic": asdict(repeat)}
    dq = run_dq_batch_check("2026-09-30", ["etf_basic"], ingestion_results=inputs)
    assert dq["results_by_dataset"]["etf_basic"]["passed"] is None
    assert dq["results_by_dataset"]["etf_basic"]["l3_status"] == "not_applicable"
    readiness = dataset_states_from_ingestion(
        {"trade_date": "2026-09-30", "t0_results": inputs, "dqc_results": dq},
        signal_date="2026-09-30",
    )
    assert readiness["etf_basic"].status == "ready"

    with closing(make_app_container()) as container:
        snapshots = container.get(ProviderSnapshotReader)
        by_dataset = {item.dataset_id: item for item in snapshots.list_snapshots()}
        metadata = container.get(MetadataQueryFacade)
        instrument = metadata.list_etf_candidates(
            asof="2026-09-30",
            cutoff=(datetime.now(UTC) + timedelta(seconds=2)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            source_snapshot_id=by_dataset["etf_basic"].snapshot_id,
        )[0]
        assert instrument.ticker == "510300"
        assert instrument.fields["trading_restriction"].value is None
        snapshot = by_dataset["etf_daily"]
        assert snapshot.payload_uri is not None
        artifact = ProviderPayloadArtifact(
            dataset_id=snapshot.dataset_id,
            source=snapshot.source,
            checksum=snapshot.checksum,
            row_count=snapshot.row_count,
            uri=snapshot.payload_uri,
        )
        payloads = container.get(ProviderPayloadReader)
        frame = payloads.read_payload(artifact)
        assert frame["close"].to_list() == [4.432]
        assert frame["source_ticker"].to_list() == ["510300.SH"]
        assert frame["knowledge_date"].cast(pl.String).to_list() == ["2026-10-01"]
        # Missing rules stay absent at the source; the published Paper seam
        # separately refuses such a version rather than inventing defaults.
        assert "etf_reference" not in by_dataset
        (root / snapshot.payload_uri).unlink()
        with pytest.raises(ValueError):
            payloads.read_payload(artifact)


@pytest.mark.integration
def test_fully_filtered_etf_roster_cannot_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, respx_mock
) -> None:
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(Path(__file__).parents[5]))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(root))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("TUSHARE_TOKEN", "recorded-provider-test")
    assert MetadataDbInitProvider().initialize(root).success

    def off_exchange_only(request: httpx.Request) -> httpx.Response:
        payload = _response(request).json()
        payload["data"]["items"][0][0] = "510300.OF"
        return httpx.Response(200, json=payload)

    respx_mock.post("http://api.tushare.pro").mock(side_effect=off_exchange_only)
    with create_ingestion_bundle("tushare") as bundle:
        result = bundle.coordinator.ingest_date("etf_basic", "2026-09-30")
        assert result.error == "EMPTY_DATA_UNEXPECTED", result
        assert not bundle.lifecycle_reader.list_complete(dataset_id="etf_basic")


_DECLARATION = {
    "confirmed_at": "2026-09-30",
    "confirmed_by": "recorded integration test",
    "instruments": [
        {
            "source_ticker": "510300.SH",
            "facts": {
                "trading_currency": {
                    "value": "CNY",
                    "unit": "text",
                    "effective_from": "2026-09-15",
                    "basis": "recorded test basis: currency",
                },
                "trading_restriction": {
                    "value": "none",
                    "unit": "text",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: restriction",
                },
                "lot_size": {
                    "value": "100",
                    "unit": "count",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: lot",
                },
                "tick_size": {
                    "value": "0.001",
                    "unit": "price",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: tick",
                },
                "settlement_cycle": {
                    "value": "1",
                    "unit": "days",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: settlement",
                },
                "price_limit_pct": {
                    "value": "0.1",
                    "unit": "ratio",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: limit",
                },
                "commission_rate": {
                    "value": "0.0001",
                    "unit": "ratio",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: commission",
                },
                "min_commission": {
                    "value": "5",
                    "unit": "cny",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: minimum",
                },
                "stamp_duty_rate": {
                    "value": "0",
                    "unit": "ratio",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: stamp",
                },
                "transfer_fee_rate": {
                    "value": "0.00001",
                    "unit": "ratio",
                    "effective_from": "2026-09-01",
                    "basis": "recorded test basis: transfer",
                },
            },
        }
    ],
}


@pytest.fixture
def configured_etf_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock,
    time_machine,
) -> tuple[Path, Path]:
    repo = Path(__file__).parents[5]
    config_root = tmp_path / "config-root"
    shutil.copytree(repo / "config", config_root / "config")
    config_path = config_root / "config" / "default" / "etf_reference.json"
    config_path.write_text(json.dumps(_DECLARATION, ensure_ascii=False))
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("TUSHARE_TOKEN", "recorded-provider-test")
    root = tmp_path / "state"
    monkeypatch.setenv("SQLITE_PATH", str(root / "metadata" / "metadata.sqlite"))
    root.mkdir()
    assert MetadataDbInitProvider().initialize(root).success
    respx_mock.post("http://api.tushare.pro").mock(side_effect=_response)
    time_machine.move_to(datetime(2026, 9, 30, 14, tzinfo=UTC), tick=False)
    with create_ingestion_bundle("tushare") as bundle:
        for dataset in ("calendar", "etf_basic", "etf_daily"):
            result = bundle.coordinator.ingest_date(dataset, "2026-09-30")
            assert result.status == "success", result
    return root, config_path


@pytest.mark.integration
@pytest.mark.pit
def test_native_etf_limit_uses_provider_and_retains_price_evidence(
    configured_etf_reference: tuple[Path, Path],
) -> None:
    with (
        create_ingestion_bundle("tushare") as bundle,
        closing(make_app_container()) as container,
    ):
        result = bundle.coordinator.ingest_date("etf_limit", "2026-09-30")
        assert result.status == "success", result
        empty = bundle.coordinator.ingest_date("etf_limit", "2026-09-29")
        assert (empty.status, empty.error) == ("failed", "EMPTY_DATA_UNEXPECTED")
        snapshots = container.get(ProviderSnapshotReader)
        (snapshot,) = snapshots.list_snapshots(dataset_id="etf_limit", source="tushare")
        reader = SnapshotReadService(
            snapshots, container.get(ProviderPayloadReader), bundle.lifecycle_reader
        )
        frame = reader.read(
            snapshot.snapshot_id, completed_before=datetime.now(UTC)
        ).frame
        assert frame.select("source_ticker", "up_limit", "down_limit").rows() == [
            ("510300.SH", 4.84, 3.96)
        ]
        assert str(frame["knowledge_date"][0]) == "2026-10-01"


@pytest.mark.integration
@pytest.mark.pit
def test_config_declaration_supplements_paper_reference_facts(
    configured_etf_reference: tuple[Path, Path],
) -> None:
    """config-source etf_reference goes through the real ingestion chain."""
    with create_ingestion_bundle("config") as bundle:
        previous_day = bundle.coordinator.ingest_date("etf_reference", "2026-09-29")
        assert previous_day.status == "skipped"
        result = bundle.coordinator.ingest_date("etf_reference", "2026-09-30")
        assert result.status == "success", result
        assert result.quality_evidence is not None
        assert result.quality_evidence.status == "equivalent_constraints"
        assert result.row_count == 10
        assert (
            bundle.coordinator.ingest_date("etf_reference", "2026-09-30").status
            == "skipped"
        )

    with closing(make_app_container()) as container:
        snapshots = container.get(ProviderSnapshotReader)
        by_dataset = {item.dataset_id: item for item in snapshots.list_snapshots()}
        declaration_snapshot = by_dataset["etf_reference"]
        assert declaration_snapshot.source == "config"
        assert declaration_snapshot.request_end == "2026-09-30"
        metadata = container.get(MetadataQueryFacade)
        instrument = metadata.list_etf_candidates(
            asof="2026-09-30",
            cutoff=(datetime.now(UTC) + timedelta(seconds=2)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            source_snapshot_id=by_dataset["etf_basic"].snapshot_id,
        )[0]
        # 身份映射按最早证据日锚定（2026-09-01），不随声明字段排序漂移。
        instrument_service = container.get(MetadataService).instrument
        assert instrument_service.resolve_instrument_ids_batch(
            ["510300.SH"], "config", "2026-09-01"
        ) == {"510300.SH": instrument.instrument_id}
        assert (
            instrument_service.resolve_instrument_ids_batch(
                ["510300.SH"], "config", "2026-08-31"
            )
            == {}
        )
        assert declaration_snapshot.payload_uri is not None
        frame = container.get(ProviderPayloadReader).read_payload(
            ProviderPayloadArtifact(
                dataset_id="etf_reference",
                source="config",
                checksum=declaration_snapshot.checksum,
                row_count=declaration_snapshot.row_count,
                uri=declaration_snapshot.payload_uri,
            )
        )
        facts = {row["field"]: row["value"] for row in frame.to_dicts()}
        expected = _DECLARATION["instruments"][0]["facts"]
        assert facts == {name: fact["value"] for name, fact in expected.items()}
        assert frame["source_ticker"].unique().to_list() == ["510300.SH"]
        assert frame.filter(pl.col("field") == "trading_currency")[
            "effective_from"
        ].to_list() == ["2026-09-15"]
        assert all(frame["basis"].str.starts_with("recorded test basis"))


@pytest.mark.integration
@pytest.mark.pit
def test_config_declaration_retains_historical_halt_on_existing_mapping(
    configured_etf_reference: tuple[Path, Path], time_machine
) -> None:
    root, config_path = configured_etf_reference
    with create_ingestion_bundle("config") as bundle:
        assert (
            bundle.coordinator.ingest_date("etf_reference", "2026-09-30").status
            == "success"
        )
        (original,) = bundle.snapshot_reader.list_snapshots(
            dataset_id="etf_reference", source="config"
        )
    with closing(make_app_container()) as container:
        identity = container.get(
            MetadataService
        ).instrument.resolve_instrument_ids_batch(
            ["510300.SH"],
            "config",
            "2026-09-01",
        )
        assert identity
    historical_halt = {
        "value": "full_session_suspension",
        "unit": "text",
        "list_date": "2012-05-28",
        "effective_from": "2026-08-27",
        "effective_to": "2026-08-29",
        "basis": "recorded test basis: historical exchange suspension",
    }
    expanded = {
        **_DECLARATION,
        "instruments": [
            *_DECLARATION["instruments"],
            {
                "source_ticker": "510300.SH",
                "facts": {"trading_restriction": historical_halt},
            },
        ],
    }
    config_path.write_text(json.dumps(expanded, ensure_ascii=False))
    next_observation = datetime(2026, 9, 30, 15, tzinfo=UTC)
    # Control SQLite's independent clock and exercise both sides of the cutoff.
    with closing(sqlite3.connect(root / "metadata" / "metadata.sqlite")) as database:
        database.execute(
            "UPDATE instrument_mapping SET created_at = ? "
            "WHERE source = 'tushare' AND source_ticker = '510300.SH'",
            (next_observation.isoformat(),),
        )
        database.commit()
    time_machine.move_to(next_observation - timedelta(seconds=1), tick=False)
    with create_ingestion_bundle("config") as bundle:
        premature = bundle.coordinator.ingest_date(
            "etf_reference", "2026-09-30", force=True
        )
        assert premature.status == "failed"
        assert "unresolved" in (premature.message or "")

    time_machine.move_to(next_observation, tick=False)
    with create_ingestion_bundle("config") as bundle:
        refreshed = bundle.coordinator.ingest_date(
            "etf_reference", "2026-09-30", force=True
        )
        assert refreshed.status == "success", refreshed
        assert refreshed.row_count == 11
        receipts = bundle.snapshot_reader.list_snapshots(
            dataset_id="etf_reference", source="config"
        )
        assert sorted(
            (receipt.created_at, receipt.row_count) for receipt in receipts
        ) == [
            (original.created_at, 10),
            (next_observation, 11),
        ]
        assert original in receipts

    with closing(make_app_container()) as container:
        instrument_service = container.get(MetadataService).instrument
        assert (
            instrument_service.resolve_instrument_ids_batch(
                ["510300.SH"], "config", "2026-08-27"
            )
            == {}
        )
        assert (
            instrument_service.resolve_instrument_ids_batch(
                ["510300.SH"], "config", "2026-09-01"
            )
            == identity
        )

    historical_halt.update(list_date="2012-05-25")
    config_path.write_text(json.dumps(expanded, ensure_ascii=False))
    with create_ingestion_bundle("config") as bundle:
        rejected = bundle.coordinator.ingest_date(
            "etf_reference", "2026-09-30", force=True
        )
        assert rejected.status == "failed"
        assert "unresolved" in (rejected.message or "")
        retained = bundle.snapshot_reader.list_snapshots(
            dataset_id="etf_reference", source="config"
        )
        assert tuple(retained) == tuple(receipts)


@pytest.mark.integration
@pytest.mark.pit
def test_config_halt_respects_completed_delisting_evidence(
    configured_etf_reference: tuple[Path, Path], respx_mock, time_machine
) -> None:
    root, config_path = configured_etf_reference

    def retirement_response(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["api_name"] == "fund_basic":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "fields": [
                            "ts_code",
                            "list_date",
                            "delist_date",
                            "status",
                            "market",
                        ],
                        "items": [["510300.SH", "20120528", "20260828", "D", "E"]],
                    },
                },
            )
        response = _response(request)
        if body["api_name"] != "etf_basic":
            return response
        payload = response.json()
        payload["data"]["items"][0][3] = "D"
        return httpx.Response(200, json=payload)

    now = datetime(2026, 9, 30, 15, tzinfo=UTC)
    time_machine.move_to(now, tick=False)
    respx_mock.post("http://api.tushare.pro").mock(side_effect=retirement_response)
    with create_ingestion_bundle("tushare") as bundle:
        receipt = bundle.coordinator.ingest_date("etf_basic", "2026-09-30", force=True)
        assert receipt.status == "success", receipt
    with closing(sqlite3.connect(root / "metadata" / "metadata.sqlite")) as database:
        database.execute(
            "UPDATE instrument_mapping SET created_at = ? "
            "WHERE source = 'tushare' AND source_ticker = '510300.SH'",
            (now.isoformat(),),
        )
        database.commit()
        assert database.execute(
            "SELECT delist_date FROM instrument WHERE ticker = '510300'"
        ).fetchone() == (None,)

    halt = {
        "value": "full_session_suspension",
        "unit": "text",
        "list_date": "2012-05-28",
        "effective_from": "2026-08-27",
        "effective_to": "2026-08-29",
        "basis": "recorded test basis: historical exchange suspension",
    }
    declaration = {
        **_DECLARATION,
        "instruments": [
            {"source_ticker": "510300.SH", "facts": {"trading_restriction": halt}}
        ],
    }
    config_path.write_text(json.dumps(declaration, ensure_ascii=False))
    time_machine.move_to(now + timedelta(seconds=2), tick=False)
    with create_ingestion_bundle("config") as bundle:
        rejected = bundle.coordinator.ingest_date("etf_reference", "2026-09-30")
        assert rejected.status == "failed", rejected
        assert not bundle.lifecycle_reader.list_complete(dataset_id="etf_reference")
    halt["effective_to"] = "2026-08-28"
    config_path.write_text(json.dumps(declaration, ensure_ascii=False))
    with create_ingestion_bundle("config") as bundle:
        accepted = bundle.coordinator.ingest_date(
            "etf_reference", "2026-09-30", force=True
        )
        assert accepted.status == "success", accepted


@pytest.mark.integration
@pytest.mark.pit
def test_config_declaration_refuses_unresolved_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock,
    time_machine,
) -> None:
    """声明引用未注册标的时摄取 fail closed：无观察行，也无 config 映射残留。"""
    repo = Path(__file__).parents[5]
    config_root = tmp_path / "config-root"
    shutil.copytree(repo / "config", config_root / "config")
    # 混合声明：510300.SH 可解析、999999.SH 未注册——整批不登记任何映射。
    declaration = {
        "confirmed_at": "2026-09-30",
        "confirmed_by": "recorded integration test",
        "instruments": [
            {
                "source_ticker": "510300.SH",
                "facts": {
                    "trading_currency": {
                        "value": "CNY",
                        "unit": "text",
                        "effective_from": "2026-09-01",
                        "basis": "recorded test basis",
                    }
                },
            },
            {
                "source_ticker": "999999.SH",
                "facts": {
                    "trading_currency": {
                        "value": "CNY",
                        "unit": "text",
                        "effective_from": "2026-09-01",
                        "basis": "recorded test basis",
                    }
                },
            },
        ],
    }
    (config_root / "config" / "default" / "etf_reference.json").write_text(
        json.dumps(declaration, ensure_ascii=False)
    )
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("TUSHARE_TOKEN", "recorded-provider-test")
    root = tmp_path / "state"
    root.mkdir()
    assert MetadataDbInitProvider().initialize(root).success
    respx_mock.post("http://api.tushare.pro").mock(side_effect=_response)
    time_machine.move_to(datetime(2026, 9, 30, 14, tzinfo=UTC), tick=False)
    with create_ingestion_bundle("tushare") as bundle:
        for dataset in ("calendar", "etf_basic", "etf_daily"):
            result = bundle.coordinator.ingest_date(dataset, "2026-09-30")
            assert result.status == "success", result
    with create_ingestion_bundle("config") as bundle:
        result = bundle.coordinator.ingest_date("etf_reference", "2026-09-30")
        assert result.status == "failed", result
        assert "unresolved" in (result.message or "") or "unresolved" in (
            result.error or ""
        )
    with closing(make_app_container()) as container:
        # 失败载荷不留 canonical 副作用：无 config 身份映射、无观察行。
        instrument_service = container.get(MetadataService).instrument
        assert (
            instrument_service.resolve_instrument_ids_batch(
                ["510300.SH"], "config", "2026-09-30"
            )
            == {}
        )
        snapshots = container.get(ProviderSnapshotReader)
        assert all(
            item.dataset_id != "etf_reference" for item in snapshots.list_snapshots()
        )
