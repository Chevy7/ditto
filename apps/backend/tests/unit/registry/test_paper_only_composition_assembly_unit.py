"""Real assembly seam: Ditto cannot resolve a real broker gateway.

自组合证明拆分（#347 试点）：这是真实装配接缝测试——构建 composition
root 的实际 DI 容器并证明 BrokerGateway 不可解析（禁止真实券商路径）。
原配对的纯符号断言（gateway 导出表）已随 #681 裁决 A 删除 paper 网关
而退场；本装配证明继续守住「容器不可解析真实券商网关」。
"""

from __future__ import annotations

import pytest
from dishka.exceptions import NoFactoryError
from ditto_apps.registry.container import make_app_container
from ditto_execution.broker.contracts import BrokerGateway
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability import (
    Metrics,
    ObservabilityConfig,
    SafeCounter,
    SafeHistogram,
    init,
    reset_for_testing,
)


def test_composition_root_has_no_broker_gateway_provider() -> None:
    container = make_app_container()
    try:
        with pytest.raises(NoFactoryError):
            container.get(BrokerGateway)
    finally:
        container.close()


def test_make_app_container_registers_capability_metric_catalogs() -> None:
    """App 容器创建后，领域服务可直接使用 capability 指标。"""
    reset_for_testing()
    container = make_app_container()
    try:
        assert isinstance(Metrics.data_records, SafeCounter)
        assert isinstance(Metrics.dq_batch_checks, SafeCounter)
    finally:
        container.close()
        reset_for_testing()


def test_make_app_container_handles_platform_initialized_metrics() -> None:
    """App 容器可从平台测试先初始化 metrics 的 worker 状态中恢复。"""
    reset_for_testing()
    init(
        ObservabilityConfig(
            environment=Environment.TESTING,
            pytest_running=True,
            metrics_enabled=True,
        ),
        force=True,
    )
    container = make_app_container()
    try:
        assert isinstance(Metrics.data_records, SafeCounter)
        assert isinstance(Metrics.factor_calc_duration, SafeHistogram)
    finally:
        container.close()
        reset_for_testing()
