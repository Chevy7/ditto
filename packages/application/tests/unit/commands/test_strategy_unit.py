"""StrategyCommandHandler 单元测试 — 策略 CRUD 命令处理（catalog-backed）."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import cast

import pytest
from ditto_application.commands.strategy import (
    CreateStrategyCommand,
    CreateStrategyHandler,
    PublishStrategyCommand,
    PublishStrategyHandler,
    UpdateStrategyCommand,
    UpdateStrategyHandler,
)
from ditto_application.exceptions import AppCommandError
from ditto_application.runtime.mutation_idempotency import (
    build_mutation_idempotency,
    canonical_resource_id,
    mutation_event_id,
)
from ditto_platform.foundation import SQLitePool
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
from ditto_strategy.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.storage.sqlite.strategy_spec_store import (
    SQLiteStrategySpecReader,
    SQLiteStrategySpecWriter,
)


def _catalog(tmp_path: Path) -> StrategyCatalogService:
    pool = SQLitePool(str(tmp_path / "strategy.db"))
    writer = SQLiteStrategySpecWriter(pool)
    writer.init_schema()
    return StrategyCatalogService(
        reader=SQLiteStrategySpecReader(pool),
        writer=writer,
    )


def _valid_spec_json() -> dict[str, object]:
    raw = json.loads(
        json.dumps(
            asdict(SEED_STRATEGY_SPECS["seed_etf_trend_swing"]),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    return cast("dict[str, object]", raw)


class TestCreateUpdatePublishStrategyHandlers:
    def test_create_update_publish_lifecycle(self, tmp_path: Path) -> None:
        catalog = _catalog(tmp_path)
        create = CreateStrategyHandler(catalog)
        update = UpdateStrategyHandler(catalog)
        publish = PublishStrategyHandler(catalog)

        spec_v1 = _valid_spec_json()
        created = create.handle(
            CreateStrategyCommand(
                strategy_id="strat-1",
                name="Test Strategy",
                spec_json=spec_v1,
                tags=("etf",),
            )
        )
        assert created.strategy_id == "strat-1"
        assert created.version == 1
        assert created.status == "draft"
        assert created.tags == ("etf",)

        published = publish.handle(
            PublishStrategyCommand(strategy_id="strat-1", version=1)
        )
        assert published is True
        active = catalog.get_active_published("strat-1")
        assert active is not None
        assert active.version == 1

        raw_params = spec_v1["params"]
        assert isinstance(raw_params, dict)
        spec_v2 = {**spec_v1, "params": {**raw_params, "max_positions": 5}}
        updated = update.handle(
            UpdateStrategyCommand(
                strategy_id="strat-1",
                name="Test Strategy v2",
                spec_json=spec_v2,
                version=1,
            )
        )
        assert updated.version == 2
        assert updated.status == "draft"

    def test_create_idempotency_replays_same_request_and_rejects_mismatch(
        self, tmp_path: Path
    ) -> None:
        catalog = _catalog(tmp_path)
        create = CreateStrategyHandler(catalog)
        spec_json = _valid_spec_json()
        resource_id = canonical_resource_id("strategy", {"strategy_id": "strat-idem"})
        idem = build_mutation_idempotency(
            operation_id="strategies_create_strategy",
            resource_id=resource_id,
            raw_key="idem-create-1",
            request_payload={"strategy_id": "strat-idem", "spec_json": spec_json},
        )

        first = create.handle(
            CreateStrategyCommand(
                strategy_id="strat-idem",
                name="Idem Strategy",
                spec_json=spec_json,
                idempotency=idem,
            )
        )
        replayed = create.handle(
            CreateStrategyCommand(
                strategy_id="strat-idem",
                name="Idem Strategy",
                spec_json=spec_json,
                idempotency=idem,
            )
        )
        assert replayed.version == first.version
        assert replayed.strategy_id == first.strategy_id

        mismatched = build_mutation_idempotency(
            operation_id="strategies_create_strategy",
            resource_id=resource_id,
            raw_key="idem-create-1",
            request_payload={"strategy_id": "strat-idem", "spec_json": {"other": True}},
        )
        with pytest.raises(AppCommandError) as exc_info:
            create.handle(
                CreateStrategyCommand(
                    strategy_id="strat-idem",
                    name="Idem Strategy",
                    spec_json=spec_json,
                    idempotency=mismatched,
                )
            )
        assert exc_info.value.details["code"] == "IDEMPOTENCY_KEY_REUSED"

    def test_update_rejects_stale_expected_version(self, tmp_path: Path) -> None:
        catalog = _catalog(tmp_path)
        create = CreateStrategyHandler(catalog)
        update = UpdateStrategyHandler(catalog)
        spec_json = _valid_spec_json()
        create.handle(
            CreateStrategyCommand(
                strategy_id="strat-cas",
                name="CAS Strategy",
                spec_json=spec_json,
            )
        )

        with pytest.raises(AppCommandError) as exc_info:
            update.handle(
                UpdateStrategyCommand(
                    strategy_id="strat-cas",
                    name="CAS v2",
                    spec_json=spec_json,
                    version=99,
                )
            )
        assert exc_info.value.details["code"] == "STRATEGY_REVISION_CONFLICT"

    @pytest.mark.parametrize("corrupt_json", ["[]", "{broken"])
    def test_corrupt_receipt_fails_closed_with_idempotency_receipt_invalid(
        self, tmp_path: Path, corrupt_json: str
    ) -> None:
        pool = SQLitePool(str(tmp_path / "corrupt_receipt.db"))
        writer = SQLiteStrategySpecWriter(pool)
        writer.init_schema()
        catalog = StrategyCatalogService(
            reader=SQLiteStrategySpecReader(pool),
            writer=writer,
        )
        spec_json = _valid_spec_json()
        resource_id = canonical_resource_id("strategy", {"strategy_id": "strat-bad"})
        idem = build_mutation_idempotency(
            operation_id="strategies_create_strategy",
            resource_id=resource_id,
            raw_key="corrupt",
            request_payload={"strategy_id": "strat-bad", "spec_json": spec_json},
        )
        conn = pool.get_connection()
        conn.execute(
            """
            INSERT INTO strategy_mutation_receipt (
                event_id, strategy_id, operation_id, request_hash,
                version, receipt_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mutation_event_id(idem),
                "strat-bad",
                idem.operation_id,
                idem.request_hash,
                1,
                corrupt_json,
                "2026-06-05T00:00:00Z",
            ),
        )
        pool.commit()

        create = CreateStrategyHandler(catalog)
        with pytest.raises(AppCommandError) as exc_info:
            create.handle(
                CreateStrategyCommand(
                    strategy_id="strat-bad",
                    name="Bad Receipt",
                    spec_json=spec_json,
                    idempotency=idem,
                )
            )
        assert exc_info.value.details["code"] == "IDEMPOTENCY_RECEIPT_INVALID"
        pool.close_all()
