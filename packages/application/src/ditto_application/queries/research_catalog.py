"""
Research catalog query facade — builtin factor registry projection.

Projects ``ALL_FACTOR_SPECS`` + live Lake v2 schema availability into
application-owned read models so API routes never import capability
packages directly.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from ditto_features.expression.analyzer import analyze_expression
from ditto_features.expression.lexer import tokenize
from ditto_features.expression.parser import ExpressionParser
from ditto_features.factors.factor_registry import (
    ALL_FACTOR_SPECS,
    BUILTIN_FACTOR_VERSIONS,
    FACTOR_GROUP_LABELS,
    FACTOR_GROUPS,
)
from ditto_features.factors.spec import FactorSpec
from ditto_platform.foundation import json_dumps_bytes

__all__ = [
    "BuiltinFactorCatalog",
    "FactorDescriptorInfo",
    "ResearchCatalogQueryFacade",
    "builtin_factor_catalog",
    "default_research_catalog_facade",
]

_CATALOG_VERSION = "lake-v2-catalog"


@dataclass(frozen=True, slots=True)
class FactorDescriptorInfo:
    """Application projection of one builtin factor descriptor."""

    factor_id: str
    resolved_payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class BuiltinFactorCatalog:
    """Content-addressed factor catalog backed directly by ``ALL_FACTOR_SPECS``."""

    version: str
    descriptors: tuple[FactorDescriptorInfo, ...]
    payload_hash: str

    @property
    def factor_ids(self) -> tuple[str, ...]:
        """Return factor identifiers in deterministic catalog order."""
        return tuple(d.factor_id for d in self.descriptors)


def _infer_lookback(spec: FactorSpec) -> int:
    if spec.computation_type != "expression" or not spec.expression.strip():
        return 0
    try:
        tokens = tokenize(spec.expression)
        ast = ExpressionParser(tokens, spec.expression).parse()
        return analyze_expression(ast).lookback
    except Exception:
        return 0


def _infer_lanes(spec: FactorSpec, group: str) -> tuple[str, ...]:
    if group == "etf" and spec.id.startswith("etf_"):
        return ("etf",)
    deps = spec.dependencies
    if any(d.startswith("etf.") for d in deps):
        return ("etf",)
    if any(
        d.startswith(("fundamentals.", "fin.", "capital.")) for d in deps
    ) or group in {"fundamental", "value", "quality", "growth", "size"}:
        return ("stock",)
    return ("stock", "etf")


def _build_builtin_factor_catalog() -> BuiltinFactorCatalog:
    group_by_id: dict[str, str] = {}
    for group_name, specs in FACTOR_GROUPS:
        for factor_id in specs:
            group_by_id[factor_id] = group_name

    descriptors: list[FactorDescriptorInfo] = []
    canonical_rows: list[dict[str, object]] = []
    for factor_id, spec in ALL_FACTOR_SPECS.items():
        group = group_by_id.get(factor_id, "other")
        lanes = _infer_lanes(spec, group)
        lookback_days = _infer_lookback(spec)
        payload: dict[str, object] = {
            "factor_id": factor_id,
            "group": group,
            "group_label": FACTOR_GROUP_LABELS.get(group, group),
            "version": BUILTIN_FACTOR_VERSIONS.get(factor_id, 1),
            "expression": spec.expression,
            "dependencies": list(spec.dependencies),
            "description": spec.description,
            "computation_type": spec.computation_type,
            "price_adjustment": spec.price_adjustment,
            "lanes": list(lanes),
            "lookback": {"value": lookback_days, "unit": "trading_days"},
            "pit_requirement": "query_clock",
        }
        descriptors.append(
            FactorDescriptorInfo(factor_id=factor_id, resolved_payload=payload)
        )
        canonical_rows.append(payload)

    digest = hashlib.sha256(
        json_dumps_bytes(
            {"version": _CATALOG_VERSION, "factors": canonical_rows}, sort_keys=True
        )
    ).hexdigest()
    return BuiltinFactorCatalog(
        version=_CATALOG_VERSION,
        descriptors=tuple(descriptors),
        payload_hash=digest,
    )


_DEFAULT_FACTOR_CATALOG = _build_builtin_factor_catalog()


def builtin_factor_catalog() -> BuiltinFactorCatalog:
    """Return the immutable builtin factor catalog built from ``ALL_FACTOR_SPECS``."""
    return _DEFAULT_FACTOR_CATALOG


class ResearchCatalogQueryFacade:
    """Project the builtin factor registry into application read models."""

    def __init__(
        self,
        factor_catalog: BuiltinFactorCatalog | None = None,
    ) -> None:
        self._factor_catalog = (
            factor_catalog if factor_catalog is not None else _DEFAULT_FACTOR_CATALOG
        )

    def list_factors(self) -> tuple[FactorDescriptorInfo, ...]:
        """Project every builtin factor descriptor in catalog order."""
        return tuple(
            FactorDescriptorInfo(
                factor_id=descriptor.factor_id,
                resolved_payload=dict(descriptor.resolved_payload),
            )
            for descriptor in self._factor_catalog.descriptors
        )

    @property
    def factor_catalog_version(self) -> str:
        """Stable version label of the builtin factor catalog."""
        return self._factor_catalog.version


def default_research_catalog_facade() -> ResearchCatalogQueryFacade:
    """Build the default facade over the builtin factor registry."""
    return ResearchCatalogQueryFacade(factor_catalog=_DEFAULT_FACTOR_CATALOG)
