"""观测系统 Provider。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from dishka import Provider, Scope, provide
from ditto_data.config.data_store import DataStoreSettings
from ditto_platform.foundation import Settings
from ditto_platform.foundation.observability import (
    ObservabilityConfig,
    init,
    shutdown,
)

from ditto_apps.registry.infra.config import RuntimeFlags

__all__ = [
    "ObservabilityLifecycle",
    "ObservabilityProvider",
]


@dataclass(frozen=True, slots=True)
class ObservabilityLifecycle:
    """Explicit DI key proving that process observability is active."""


class ObservabilityProvider(Provider):
    """观测系统 Provider（单栈结构化日志生命周期）。"""

    scope = Scope.APP

    @provide
    def observability_config(
        self,
        settings: Settings,
        data_store_settings: DataStoreSettings,
        runtime_flags: RuntimeFlags,
    ) -> ObservabilityConfig:
        """构建观测配置对象。"""
        obs = settings.observability
        env = settings.system.environment

        return ObservabilityConfig(
            service_name="ditto-server",
            environment=env,
            log_dir=str(data_store_settings.paths.utility.logs),
            log_level=obs.log_level,
            log_format=obs.log_format,
            log_to_console=obs.log_to_console,
            log_to_file=obs.log_to_file,
            pytest_running=runtime_flags.pytest_running,
            assertions_enabled=runtime_flags.assertions_enabled,
            verbose_logging=runtime_flags.verbose_logging,
        )

    @provide
    def observability(
        self, config: ObservabilityConfig
    ) -> Iterator[ObservabilityLifecycle]:
        """初始化并在生命周期结束时关闭日志系统。"""
        init(config)
        yield ObservabilityLifecycle()
        shutdown()
