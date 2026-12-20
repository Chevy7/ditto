"""Unit tests for the strategy catalog HTTP routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from ditto_application.commands.strategy import (
    CreateStrategyHandler,
    UpdateStrategyHandler,
)
from ditto_application.contracts.core import (
    SpecChange,
    StrategyActiveInfo,
    StrategySpecInfo,
    StrategySpecValidationInfo,
    StrategyVersionDetailInfo,
    StrategyVersionDiffInfo,
    StrategyVersionInfo,
)
from ditto_application.exceptions import AppCommandError
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_apps.api.errors import APIError
from ditto_apps.api.routes.strategy import (
    create_strategy,
    diff_strategy_version,
    get_active_strategy,
    get_strategy_version_detail,
    list_strategy_versions,
    router,
    update_strategy,
    validate_strategy_version,
)
from ditto_apps.models.strategy import (
    CreateStrategyRequest,
    StrategySpecValidateRequest,
    UpdateStrategyRequest,
)
from fastapi.routing import APIRoute

pytestmark = pytest.mark.asyncio


def _orig[T](
    function: Callable[..., Awaitable[T]],
) -> Callable[..., Coroutine[Any, Any, T]]:
    return cast(
        "Callable[..., Coroutine[Any, Any, T]]",
        function.__dict__["__dishka_orig_func__"],
    )


async def test_router_exposes_only_catalog_routes_without_removed_governance_ops() -> (
    None
):
    routes = {
        (method, route.path)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or ())
    }
    assert routes == {
        ("POST", "/strategies"),
        ("GET", "/strategies"),
        ("GET", "/strategies/{strategy_id}"),
        ("PUT", "/strategies/{strategy_id}"),
        ("GET", "/strategies/{strategy_id}/versions"),
        ("GET", "/strategies/{strategy_id}/versions/{version}"),
        ("GET", "/strategies/{strategy_id}/active"),
        ("POST", "/strategies/{strategy_id}/versions/{version}/validate"),
        ("GET", "/strategies/{strategy_id}/versions/{version}/diff"),
    }


async def test_create_and_update_strategy_delegate_and_map_conflicts() -> None:
    create_handler = MagicMock(spec=CreateStrategyHandler)
    create_handler.handle.return_value = StrategySpecInfo(
        strategy_id="strat-1",
        name="Alpha",
        spec_json={"template": "etf_rotation"},
        version=1,
        status="draft",
        created_at="2026-12-13T00:00:00Z",
        tags=("etf",),
    )
    created = await _orig(create_strategy)(
        request=CreateStrategyRequest(
            strategy_id="strat-1",
            name="Alpha",
            spec_json={"template": "etf_rotation"},
            tags=["etf"],
        ),
        handler=create_handler,
        idempotency_key="test-create-1",
    )
    assert created.data.strategy_id == "strat-1"
    assert created.data.version == 1

    update_handler = MagicMock(spec=UpdateStrategyHandler)
    update_handler.handle.side_effect = AppCommandError(
        "revision conflict",
        details={"code": "STRATEGY_REVISION_CONFLICT"},
    )
    with pytest.raises(APIError) as exc_info:
        await _orig(update_strategy)(
            strategy_id="strat-1",
            request=UpdateStrategyRequest(
                name="Alpha v2",
                spec_json={"template": "etf_rotation"},
                version=1,
            ),
            handler=update_handler,
            idempotency_key="test-update-1",
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.error_code == "STRATEGY_REVISION_CONFLICT"


async def test_query_validate_and_diff_routes_map_read_models() -> None:
    facade = MagicMock(spec=StrategyQueryFacade)
    facade.list_versions.return_value = [
        StrategyVersionInfo(
            strategy_id="strat-1",
            version=1,
            parent_version=None,
            spec_hash="a" * 64,
            state="published",
            review_outcome="approved",
            created_at="2026-12-13T00:00:00Z",
        )
    ]
    versions = await _orig(list_strategy_versions)(strategy_id="strat-1", facade=facade)
    assert len(versions.data) == 1
    assert versions.data[0].state == "published"

    facade.get_version_detail.return_value = StrategyVersionDetailInfo(
        strategy_id="strat-1",
        version=1,
        canonical_spec={"template": "etf_rotation"},
        spec_hash="a" * 64,
        parent_version=None,
        state="published",
        review_outcome="approved",
        created_at="2026-12-13T00:00:00Z",
    )
    detail = await _orig(get_strategy_version_detail)(
        strategy_id="strat-1", version=1, facade=facade
    )
    assert detail.data.spec_hash == "a" * 64

    facade.get_active.return_value = StrategyActiveInfo(
        strategy_id="strat-1",
        active_version=1,
        pointer_revision=1,
        spec=StrategySpecInfo(
            strategy_id="strat-1",
            name="Alpha",
            spec_json={"template": "etf_rotation"},
            version=1,
            status="active",
            created_at="2026-12-13T00:00:00Z",
            tags=("etf",),
        ),
    )
    active = await _orig(get_active_strategy)(strategy_id="strat-1", facade=facade)
    assert active.data.active_version == 1

    facade.validate_spec.return_value = StrategySpecValidationInfo(
        strategy_id="strat-1",
        version=1,
        canonical_hash="b" * 64,
        base_spec_hash="a" * 64,
        changed=True,
        valid=True,
        errors=(),
    )
    validated = await _orig(validate_strategy_version)(
        strategy_id="strat-1",
        version=1,
        request=StrategySpecValidateRequest(spec_json={"template": "etf_rotation"}),
        facade=facade,
    )
    assert validated.data.valid is True

    facade.diff_version.return_value = StrategyVersionDiffInfo(
        strategy_id="strat-1",
        version=2,
        parent_version=1,
        base_spec_hash="a" * 64,
        target_spec_hash="b" * 64,
        changed=True,
        changes=(
            SpecChange(path="/params/top_k", op="replace", old_value=3, new_value=5),
        ),
    )
    diff = await _orig(diff_strategy_version)(
        strategy_id="strat-1", version=2, facade=facade
    )
    assert len(diff.data.changes) == 1
    assert diff.data.changes[0].path == "/params/top_k"


async def test_legacy_strategy_routes_marked_deprecated() -> None:
    """All legacy /api/v1/strategies/* routes carry FastAPI deprecated=True."""
    from ditto_apps.api.routes.strategy import router as legacy_router
    from fastapi.routing import APIRoute

    api_routes = [r for r in legacy_router.routes if isinstance(r, APIRoute)]
    assert len(api_routes) == 9
    assert all(r.deprecated is True for r in api_routes)
