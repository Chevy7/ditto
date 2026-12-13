"""Tests for StrategyQueryFacade — catalog-backed strategy read models."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

from ditto_application.commands.strategy import (
    CreateStrategyCommand,
    CreateStrategyHandler,
    PublishStrategyCommand,
    PublishStrategyHandler,
    UpdateStrategyCommand,
    UpdateStrategyHandler,
)
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_platform.foundation import SQLitePool
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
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
