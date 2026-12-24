"""Real assembly seam: Ditto has no broker gateway module or DI provider.

自组合证明拆分（#347 试点）：确认旧 `ditto_execution.broker` 网关模块已彻底退役，
且 composition root 实际 DI 容器在所有 Dishka scope 中均不包含任何券商下单/网关提供者。
"""

from __future__ import annotations

import importlib.util

from ditto_apps.registry.container import make_app_container


def _is_broker_gateway_hint(type_hint: object) -> bool:
    module = getattr(type_hint, "__module__", "")
    qualname = getattr(type_hint, "__qualname__", getattr(type_hint, "__name__", ""))
    return (
        isinstance(module, str) and module.startswith("ditto_execution.broker.")
    ) or (isinstance(qualname, str) and "brokergateway" in qualname.lower())


def test_composition_root_has_no_broker_gateway_provider() -> None:
    assert importlib.util.find_spec("ditto_execution.broker") is None
    container = make_app_container()
    try:
        total_factories = 0
        broker_keys: list[tuple[object, object]] = []
        registry = container.registry
        while registry is not None:
            factories = registry.factories
            total_factories += len(factories)
            broker_keys.extend(
                (registry.scope, key.type_hint)
                for key in factories
                if _is_broker_gateway_hint(key.type_hint)
            )
            registry = registry.child_registry
        assert total_factories > 0
        assert broker_keys == []
    finally:
        container.close()
