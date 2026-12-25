"""Unit tests for research catalog routes — governed core-factor registry surface."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast
from unittest.mock import MagicMock

import pytest
from ditto_application.queries.research_catalog import (
    FactorDescriptorInfo,
    ResearchCatalogQueryFacade,
)
from ditto_apps.api.routes.research_catalog_routes import (
    list_research_factors,
)
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.research import (
    FactorDescriptorResponse,
)

pytestmark = pytest.mark.asyncio

_FactorRoute = Callable[..., Awaitable[APIResponse[list[FactorDescriptorResponse]]]]


@pytest.fixture(autouse=True)
def _inline_catalog_route_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run_inline(
        func: Callable[..., object], /, *args: object, **kwargs: object
    ) -> object:
        return func(*args, **kwargs)

    monkeypatch.setattr(
        "ditto_apps.api.routes.research_catalog_routes.run_blocking", run_inline
    )


def _factor_info() -> FactorDescriptorInfo:
    return FactorDescriptorInfo(
        factor_id="momentum_1m", resolved_payload={"id": "momentum_1m"}
    )


def _unwrap(route: Callable[..., object]) -> Callable[..., object]:
    return cast(Callable[..., object], getattr(route, "__dishka_orig_func__", route))


async def test_list_factors_returns_responses() -> None:
    facade = MagicMock(spec=ResearchCatalogQueryFacade)
    facade.list_factors.return_value = (_factor_info(),)
    route = cast(_FactorRoute, _unwrap(list_research_factors))

    result = await route(facade=facade)

    assert result.data == [
        FactorDescriptorResponse(
            factor_id="momentum_1m", resolved_payload={"id": "momentum_1m"}
        )
    ]
