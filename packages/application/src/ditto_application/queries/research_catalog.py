"""
Research catalog query facade — builtin node + factor registry projection.

Projects the immutable strategy node registry and ``ALL_FACTOR_SPECS`` + live
Lake v2 schema availability into application-owned read models so API routes
never import capability packages directly.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

import orjson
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
from ditto_strategy.alpha.node_registry import (
    NodeDescriptor,
    NodeRegistry,
    default_node_registry,
)

__all__ = [
    "BuiltinFactorCatalog",
    "FactorDescriptorInfo",
    "NodeDescriptorInfo",
    "ResearchCatalogQueryFacade",
    "builtin_factor_catalog",
    "default_research_catalog_facade",
]

_CATALOG_VERSION = "lake-v2-catalog"


@dataclass(frozen=True, slots=True)
class NodeDescriptorInfo:
    """Application projection of one immutable node descriptor."""

    node_type: str
    version: str
    category: str
    display_name: str
    implementation_key: str
    config_schema: Mapping[str, str]
    default_config: Mapping[str, object]
    required_datasets: tuple[str, ...]
    capability_tags: tuple[str, ...]
    deterministic: bool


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
        orjson.dumps(
            {"version": _CATALOG_VERSION, "factors": canonical_rows},
            option=orjson.OPT_SORT_KEYS,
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


def _to_node_info(descriptor: NodeDescriptor) -> NodeDescriptorInfo:
    """Project a capability descriptor into an application read model."""
    return NodeDescriptorInfo(
        node_type=descriptor.node_type,
        version=descriptor.version,
        category=descriptor.category.value,
        display_name=descriptor.display_name,
        implementation_key=descriptor.implementation_key,
        config_schema={
            key: str(value) for key, value in descriptor.config_schema.items()
        },
        default_config=dict(descriptor.default_config),
        required_datasets=descriptor.required_datasets,
        capability_tags=descriptor.capability_tags,
        deterministic=descriptor.deterministic,
    )


class ResearchCatalogQueryFacade:
    """Project the builtin node + factor registries into read models."""

    def __init__(
        self,
        node_registry: NodeRegistry,
        factor_catalog: BuiltinFactorCatalog | None = None,
    ) -> None:
        self._node_registry = node_registry
        self._factor_catalog = (
            factor_catalog if factor_catalog is not None else _DEFAULT_FACTOR_CATALOG
        )

    def list_node_descriptors(self) -> tuple[NodeDescriptorInfo, ...]:
        """Project every builtin node descriptor in registry order."""
        return tuple(
            _to_node_info(descriptor) for descriptor in self._node_registry.descriptors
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
    def node_manifest_hash(self) -> str:
        """Stable manifest hash of the builtin node registry."""
        return self._node_registry.manifest_hash

    @property
    def factor_catalog_version(self) -> str:
        """Stable version label of the builtin factor catalog."""
        return self._factor_catalog.version


def default_research_catalog_facade() -> ResearchCatalogQueryFacade:
    """Build the default facade over the builtin registries."""
    return ResearchCatalogQueryFacade(
        node_registry=default_node_registry(),
        factor_catalog=_DEFAULT_FACTOR_CATALOG,
    )
