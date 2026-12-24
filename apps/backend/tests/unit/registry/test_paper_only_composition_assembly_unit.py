"""Real assembly seam: Ditto has no broker gateway module or DI provider.

自组合证明拆分（#347 试点）：确认旧 `ditto_execution.broker` 网关模块已彻底退役，
且 composition root 实际 DI 容器不包含任何券商下单/网关提供者。
"""

from __future__ import annotations

import importlib.util

from ditto_apps.registry.container import make_app_container


def test_composition_root_has_no_broker_gateway_provider() -> None:
    assert importlib.util.find_spec("ditto_execution.broker") is None
    container = make_app_container()
    try:
        factories = getattr(container.registry, "factories", {})
        broker_keys = [
            key
            for key in factories
            if "brokergateway" in repr(key).lower()
            or "ditto_execution.broker." in repr(key)
        ]
        assert broker_keys == []
    finally:
        container.close()
