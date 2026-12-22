"""观测系统生命周期管理（结构化日志初始化 + 关闭）。"""

from __future__ import annotations

from ._registry import (
    get_config as _get_config,
)
from ._registry import (
    is_initialized as _is_initialized,
)
from ._registry import (
    reset as _reset,
)
from ._registry import (
    set_config as _set_config,
)
from ._registry import (
    set_initialized as _set_initialized,
)
from .config import ObservabilityConfig
from .logging import configure_logging, logger


def init(config: ObservabilityConfig, *, force: bool = False) -> None:
    """初始化结构化日志观测系统（显式配置）。"""
    if _is_initialized() and not force:
        stored = _get_config()
        if stored and stored != config:
            msg = "Observability already initialized with different config"
            raise RuntimeError(msg)
        return

    _set_config(config)

    configure_logging(config)

    effective = config.get_effective_config()
    if effective.verbose_logging:
        logger.info(
            "Observability initialized",
            event="observability_init",
            service=config.service_name,
            environment=config.environment.value,
        )

    _set_initialized(True)


def shutdown() -> None:
    """优雅关闭，刷新并重置观测注册表状态。"""
    try:
        complete_fn = getattr(logger, "complete", None)
        if callable(complete_fn):
            complete_fn()
    except Exception as e:
        logger.debug(
            "Graceful shutdown completed with warnings",
            error=str(e),
        )

    _reset()


def reset_for_testing() -> None:
    """重置观测注册表状态（测试用）。"""
    try:
        shutdown()
    except Exception:
        _reset()
