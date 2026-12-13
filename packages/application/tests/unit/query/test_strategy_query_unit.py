"""Tests for StrategyQueryFacade — catalog-backed strategy read models."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

import pytest
from ditto_application.commands.strategy import (
    CreateStrategyCommand,
    CreateStrategyHandler,
    PublishStrategyCommand,
    PublishStrategyHandler,
    UpdateStrategyCommand,
    UpdateStrategyHandler,
)
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_application.strategy_spec_deserialization import deserialize_strategy_spec
from ditto_platform.foundation import SQLitePool
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
from ditto_strategy.alpha.spec_codec import legacy_v2_spec_hash
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.storage.sqlite.strategy_spec_store import (
    SQLiteStrategySpecReader,
    SQLiteStrategySpecWriter,
)


def _setup(tmp_path: Path) -> tuple[StrategyCatalogService, StrategyQueryFacade]:
    pool = SQLitePool(str(tmp_path / "strategy_query.db"))
    writer = SQLiteStrategySpecWriter(pool)
    writer.init_schema()
    catalog = StrategyCatalogService(
        reader=SQLiteStrategySpecReader(pool),
        writer=writer,
    )
    return catalog, StrategyQueryFacade(catalog_service=catalog)


def _valid_spec() -> dict[str, object]:
    return deepcopy(asdict(SEED_STRATEGY_SPECS["seed_etf_industry_rotation"]))


def test_list_get_versions_active_validate_and_diff(tmp_path: Path) -> None:
    catalog, facade = _setup(tmp_path)
    create = CreateStrategyHandler(catalog)
    update = UpdateStrategyHandler(catalog)
    publish = PublishStrategyHandler(catalog)

    spec_v1 = _valid_spec()
    create.handle(
        CreateStrategyCommand(
            strategy_id="s-1",
            name="Strategy One",
            spec_json=spec_v1,
            tags=("etf",),
        )
    )
    publish.handle(PublishStrategyCommand(strategy_id="s-1", version=1))

    specs = facade.list_specs()
    assert len(specs) == 1
    assert specs[0].strategy_id == "s-1"
    assert specs[0].status == "published"

    detail = facade.get_version_detail("s-1", 1)
    assert detail is not None
    assert detail.state == "published"
    assert detail.review_outcome == "approved"
    assert len(detail.spec_hash) == 64

    active = facade.get_active("s-1")
    assert active is not None
    assert active.active_version == 1

    spec_v2 = deepcopy(spec_v1)
    raw_params = spec_v2["params"]
    assert isinstance(raw_params, dict)
    params = dict(raw_params)
    params["top_k"] = 7
    spec_v2["params"] = params

    validation = facade.validate_spec("s-1", 1, spec_v2)
    assert validation is not None
    assert validation.valid is True
    assert validation.changed is True

    update.handle(
        UpdateStrategyCommand(
            strategy_id="s-1",
            name="Strategy One v2",
            spec_json=spec_v2,
            version=1,
        )
    )

    versions = facade.list_versions("s-1")
    assert [v.version for v in versions] == [2, 1]
    assert versions[0].state == "draft"
    assert versions[1].state == "published"

    diff = facade.diff_version("s-1", 2)
    assert diff is not None
    assert diff.parent_version == 1
    assert any("top_k" in change.path for change in diff.changes)

    assert facade.get_version_detail("missing", 1) is None


def test_pre3c_legacy_v2_hash_lineage_and_empty_hash_diff_guard(
    tmp_path: Path,
) -> None:
    catalog, facade = _setup(tmp_path)
    spec_v1 = _valid_spec()
    record_v1 = StrategySpecRecord(
        strategy_id="s-legacy",
        name="Legacy Seed",
        spec_json=spec_v1,
        version=1,
        created_at="2026-06-01T00:00:00Z",
    )
    v2_hash = legacy_v2_spec_hash(deserialize_strategy_spec(record_v1))
    catalog.save_spec(
        StrategySpecRecord(
            strategy_id="s-legacy",
            name="Legacy Seed",
            spec_json=spec_v1,
            spec_hash=v2_hash,
            version=1,
            created_at="2026-06-01T00:00:00Z",
        ),
        state="published",
    )

    detail = facade.get_version_detail("s-legacy", 1)
    assert detail is not None
    assert detail.spec_hash == v2_hash

    validation = facade.validate_spec("s-legacy", 1, deepcopy(spec_v1))
    assert validation is not None
    assert validation.valid is True
    assert validation.changed is False

    # Tampered hash must still fail closed.
    catalog.save_spec(
        StrategySpecRecord(
            strategy_id="s-tampered",
            name="Tampered",
            spec_json=spec_v1,
            spec_hash="0" * 64,
            version=1,
            created_at="2026-06-01T00:00:00Z",
        ),
        state="draft",
    )
    with pytest.raises(AppQueryError) as exc_info:
        facade.get_version_detail("s-tampered", 1)
    assert exc_info.value.details["code"] == "STRATEGY_VERSION_SPEC_HASH_MISMATCH"

    # Empty spec_hash on both versions must not short-circuit diff_version.
    spec_v2 = deepcopy(spec_v1)
    raw_params = spec_v2["params"]
    assert isinstance(raw_params, dict)
    spec_v2["params"] = {**raw_params, "top_k": 9}
    catalog.save_spec(
        StrategySpecRecord(
            strategy_id="s-empty-hash",
            name="Empty v1",
            spec_json=spec_v1,
            spec_hash="",
            version=1,
        ),
        state="draft",
    )
    catalog.save_spec(
        StrategySpecRecord(
            strategy_id="s-empty-hash",
            name="Empty v2",
            spec_json=spec_v2,
            spec_hash="",
            version=2,
            parent_version=1,
        ),
        state="draft",
    )
    diff = facade.diff_version("s-empty-hash", 2)
    assert diff is not None
    assert diff.changed is True
    assert any("top_k" in change.path for change in diff.changes)
