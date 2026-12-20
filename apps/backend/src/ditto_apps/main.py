"""
Ditto FastAPI 主应用.

量化系统的REST API服务器入口点
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from collections.abc import AsyncGenerator
from contextlib import ExitStack, asynccontextmanager
from typing import Protocol, TypeVar, cast

# Third-party imports
import granian
import orjson

# Local imports - using editable packages
from dishka.integrations.fastapi import setup_dishka
from ditto_platform.foundation import (
    ConfigInitCoordinator,
    ConfigInitError,
    InitScope,
    Metrics,
    Settings,
    SQLitePool,
    get_environment,
    logger,
)
from ditto_platform.foundation.storage import acquire_server_runtime_lock
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ditto_apps.api.app_metadata import (
    APP_DESCRIPTION,
    APP_TITLE,
    APP_VERSION,
    BuildMetadata,
    generate_stable_operation_id,
    openapi_license_info,
    openapi_servers,
)
from ditto_apps.api.cors import configure_cors, configure_origin_guard
from ditto_apps.api.maturity import OPENAPI_TAGS
from ditto_apps.api.routes.system import (
    get_status,
    health_check,
    readiness_check,
    root,
)
from ditto_apps.api.static_web import configure_static_web
from ditto_apps.config.runtime import (
    RuntimePaths,
    resolve_web_dist_dir,
    resolve_workstation_port,
)
from ditto_apps.jobs.flows.backtest import recover_workbench_backtests
from ditto_apps.jobs.scheduler import EmbeddedWaveScheduler, SchedulerOptions
from ditto_apps.jobs.subprocess_executor import shutdown_subprocess_executor
from ditto_apps.middleware import (
    HTTPObservabilityMiddleware,
    configure_exception_handlers,
)
from ditto_apps.openapi_contract import (
    canonical_contract_sha256,
    configure_openapi,
    register_application_routes,
    standard_error_responses,
)
from ditto_apps.registry.container import make_async_app_container
from ditto_apps.registry.infra.config import data_store_settings_type
from ditto_apps.registry.infra.observability import ObservabilityLifecycle
from ditto_apps.registry.runtime_handles import RuntimeDatabaseHandles

T = TypeVar("T")


_generate_stable_operation_id = generate_stable_operation_id
ditto_version = APP_VERSION

__all__ = ["app", "get_status", "health_check", "readiness_check", "root"]


class AsyncContainerProtocol(Protocol):
    """简化版容器协议（屏蔽未标注的第三方类型）。"""

    async def get(self, dependency_type: type[T]) -> T:
        """获取依赖实例。"""
        ...

    async def close(self) -> None:
        """关闭容器并释放资源。"""
        ...


class ORJSONResponse(JSONResponse):
    """
    使用 orjson 的 FastAPI 响应类.

    性能提升：
    - 序列化：4.5-11.5x 更快
    - 反序列化：2-5x 更快
    - 内存占用：更小
    """

    def render(self, content: object) -> bytes:
        """使用 orjson 序列化内容."""
        # 记录序列化指标
        start_time = time.monotonic()

        # 使用 orjson 序列化
        result = orjson.dumps(content)

        # 记录序列化耗时
        duration = time.monotonic() - start_time
        Metrics.json_serialize_duration.record(duration)
        Metrics.json_bytes_total.add(len(result))

        return result


def _resolve_scheduler_auto_catchup(*, is_testing: bool) -> bool:
    raw = os.getenv("DITTO_SCHEDULER_AUTO_CATCHUP", "").strip().lower()
    if raw in {"1", "true", "yes"}:
        return True
    if raw in {"0", "false", "no"}:
        return False
    return not is_testing


def _start_embedded_scheduler(
    *,
    runtime_paths: RuntimePaths,
    runtime_handles: RuntimeDatabaseHandles,
    is_testing: bool,
) -> EmbeddedWaveScheduler:
    scheduler = EmbeddedWaveScheduler(
        state_root=runtime_paths.state_root,
        catchup_probe=runtime_handles.catchup_probe,
        alert_manager=runtime_handles.alert_manager,
        options=SchedulerOptions(
            auto_catchup=_resolve_scheduler_auto_catchup(is_testing=is_testing),
            alert_service=getattr(runtime_handles, "alert_service", None),
            alert_evaluators=getattr(runtime_handles, "alert_evaluators", None),
        ),
    )
    scheduler.start()
    return scheduler


async def _stop_runtime_services(
    app: FastAPI,
    *,
    recovery_stop: threading.Event,
    recovery_task: asyncio.Task[list[str]] | None,
) -> None:
    """Stop recovery, embedded scheduler, and bounded subprocess pool cleanly."""
    app.state.runtime_initialized = False
    recovery_stop.set()
    if recovery_task is not None:
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(recovery_task, timeout=2.0)
    active_scheduler = getattr(app.state, "wave_scheduler", None)
    if isinstance(active_scheduler, EmbeddedWaveScheduler):
        active_scheduler.shutdown(wait=False)
    app.state.wave_scheduler = None
    app.state.runtime_handles = None
    await asyncio.to_thread(shutdown_subprocess_executor, wait=True, timeout=5.0)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """
    Application lifespan manager（使用 dishka 容器）.

    容器负责：
    - Observability 初始化/关闭
    - SQLitePool 创建/关闭
    - Data 初始化

    注意：dishka 中间件在应用创建后立即设置，而不是在 lifespan 中。
    """
    logger.info("Starting Ditto API server", event="server_start")
    app.state.runtime_initialized = False

    # 从 app.state 获取容器（由 setup_dishka 设置）
    container = app.state.dishka_container
    typed_container = cast(AsyncContainerProtocol, container)

    recovery_stop = threading.Event()
    recovery_task: asyncio.Task[list[str]] | None = None
    runtime_lock_stack = ExitStack()
    try:
        runtime_paths = await typed_container.get(RuntimePaths)
        app.state.runtime_paths = runtime_paths
        # Hold the server runtime lock BEFORE touching any SQLite DB via startup
        # init providers (WorkstationDbInitProvider / R4RiskSchemaInitProvider) or
        # opening connection pools, so restore exclusion covers full startup.
        runtime_lock_stack.enter_context(
            acquire_server_runtime_lock(runtime_paths.state_root)
        )

        # 生命周期型 provider 不会被 Dishka 隐式实例化；HTTP 服务必须显式
        # 启动它，确保首个请求前 tracing/metrics/kernel bridge 已就绪。
        await typed_container.get(ObservabilityLifecycle)

        # 初始化配置（fail-fast 模式）
        coordinator: ConfigInitCoordinator = await typed_container.get(
            ConfigInitCoordinator
        )
        data_store_settings = await typed_container.get(data_store_settings_type())
        try:
            coordinator.initialize(
                scope=InitScope.STARTUP,
                data_root=data_store_settings.resolved_state_root,
            )
            data_store_settings.resolved_lake_root.mkdir(parents=True, exist_ok=True)
        except ConfigInitError as e:
            logger.error(
                "Startup initialization failed",
                event="config_init_failed",
                failed_providers=e.failed_providers,
                details=e.details,
            )
            raise SystemExit(1) from e
        logger.info(
            "Configuration initialized",
            event="config_init_complete",
            data_root=str(data_store_settings.resolved_data_root),
            state_root=str(data_store_settings.resolved_state_root),
        )

        app.state.settings = await typed_container.get(Settings)
        runtime_paths.cache_root.mkdir(parents=True, exist_ok=True)
        app.state.build_metadata = BuildMetadata.from_environment(
            generated_contract_sha256=canonical_contract_sha256(),
            production=app.state.settings.is_production,
        )
        # Complete schema validation & migrations across all 3 SQLite databases
        # and start the embedded APScheduler 3.11 before reporting readiness.
        await typed_container.get(SQLitePool)
        runtime_handles = await typed_container.get(RuntimeDatabaseHandles)
        app.state.runtime_handles = runtime_handles
        app.state.wave_scheduler = _start_embedded_scheduler(
            runtime_paths=runtime_paths,
            runtime_handles=runtime_handles,
            is_testing=app.state.settings.is_testing,
        )

        recovery_task = asyncio.create_task(
            asyncio.to_thread(
                recover_workbench_backtests,
                stop_event=recovery_stop,
            ),
            name="ditto-workbench-backtest-recovery",
        )
        app.state.runtime_initialized = True

        yield
    except SystemExit:
        raise
    except Exception as e:
        logger.exception(
            "Failed to initialize application",
            event="server_init_failed",
            error=str(e),
        )
        raise
    finally:
        try:
            try:
                await _stop_runtime_services(
                    app,
                    recovery_stop=recovery_stop,
                    recovery_task=recovery_task,
                )
            finally:
                # 关闭容器（自动清理所有资源），即使后台停止异常也必须释放连接
                logger.info("Shutting down Ditto API server", event="server_shutdown")
                await typed_container.close()
        finally:
            runtime_lock_stack.close()


# 创建FastAPI应用实例
app = FastAPI(
    title=APP_TITLE,
    description=APP_DESCRIPTION,
    version=ditto_version,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_tags=OPENAPI_TAGS,
    servers=openapi_servers(),
    license_info=openapi_license_info(),
    lifespan=lifespan,
    generate_unique_id_function=_generate_stable_operation_id,
    responses=standard_error_responses(),
    default_response_class=ORJSONResponse,  # 使用 orjson 提升性能
    # Ditto's HTTPObservabilityMiddleware owns bounded HTTP spans/metrics/logs;
    # disable FastAPI 0.168+ native OTel middleware to avoid duplicate spans
    # and unsampled parent-span leakage.
    telemetry={
        "tracing": False,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
    },
)

configure_openapi(app)

# 在应用启动前设置 dishka（必须在 lifespan 之外）
# 这样中间件可以在应用启动前添加
container = make_async_app_container()
setup_dishka(container=container, app=app)

_env = get_environment()
register_application_routes(app, include_debug=not _env.is_production)

_web_dist_dir = resolve_web_dist_dir()
configure_static_web(app, web_dist_dir=_web_dist_dir)

# The guard is innermost so denied browser requests still receive correlation,
# bounded metrics, a root span, and one terminal log from the HTTP boundary.
configure_origin_guard(
    app,
    allow_same_origin_loopback=_web_dist_dir is not None,
)
app.add_middleware(HTTPObservabilityMiddleware)

# CORS is outermost so allowed Web origins can read structured error responses;
# its origin guard rejects disallowed browser requests before route execution.
configure_cors(app, origin_guard_already_installed=True)


# 注册与纯契约工厂一致的异常响应边界。
configure_exception_handlers(app)


if __name__ == "__main__":
    from granian.constants import Interfaces

    from ditto_apps.registry.infra.config import preload_runtime_secrets

    listen_port = resolve_workstation_port()
    preload_runtime_secrets()
    granian.Granian(
        "ditto_apps.main:app",
        address="127.0.0.1",
        port=listen_port,
        interface=Interfaces.ASGI,  # FastAPI 需要 ASGI 接口
        workers=1,
    ).serve()
