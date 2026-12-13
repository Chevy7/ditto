"""Tests for ResearchCatalogQueryFacade — builtin factor registry projection."""

from __future__ import annotations

from ditto_application.queries.research_catalog import (
    FactorDescriptorInfo,
    ResearchCatalogQueryFacade,
    builtin_factor_catalog,
)


def _facade() -> ResearchCatalogQueryFacade:
    return ResearchCatalogQueryFacade(factor_catalog=builtin_factor_catalog())


class TestListFactors:
    """list_factors projects the governed catalog order and payload hash."""

    def test_returns_factor_ids_in_catalog_order(self) -> None:
        facade = _facade()

        result = facade.list_factors()

        expected_ids = builtin_factor_catalog().factor_ids
        assert tuple(item.factor_id for item in result) == expected_ids
        assert all(isinstance(item, FactorDescriptorInfo) for item in result)

    def test_factor_payload_is_non_empty_snapshot(self) -> None:
        facade = _facade()

        result = facade.list_factors()

        assert len(result) > 0
        assert result[0].resolved_payload


class TestCatalogIdentity:
    """Factor catalog version exposes stable registry identity."""

    def test_factor_catalog_version_matches(self) -> None:
        facade = _facade()

        assert facade.factor_catalog_version == builtin_factor_catalog().version
