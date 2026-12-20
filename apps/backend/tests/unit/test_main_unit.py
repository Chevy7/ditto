"""Tests for FastAPI main application async endpoints."""

import importlib.metadata
import json

import ditto_apps.main as main_module
import pytest
from ditto_application.processes.ingestion.wave_catchup import WaveCatchupProbe
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.api.routes import system as system_routes
from ditto_apps.api.routes.debug import generate_test_logs
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.jobs.scheduler import EmbeddedWaveScheduler, SchedulerOptions
from ditto_apps.main import (
    app,
    get_status,
    health_check,
    root,
)
from ditto_apps.registry.infra.observability import ObservabilityLifecycle
from ditto_apps.registry.runtime_handles import RuntimeDatabaseHandles
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.reference.store import ReferenceStore
from ditto_platform.foundation import (
    ConfigInitCoordinator,
    Environment,
    ObservabilitySettings,
    Settings,
    SQLitePool,
    SystemSettings,
)
from ditto_platform.services import AlertManager, TemplateEngine
from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.requests import Request

ditto_version = importlib.metadata.version("ditto")


def _make_request(*, path: str = "/api/v1/status") -> Request:
    app.state.settings = Settings(
        system=SystemSettings(environment=Environment.TESTING),
        observability=ObservabilitySettings(),
    )
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": [],
        "app": app,
    }
    return Request(scope)


@pytest.mark.unit
class TestFastAPIEndpoints:
    """Tests for FastAPI async endpoint functions."""

    @pytest.mark.asyncio
    async def test_root_endpoint(self):
        """Test root endpoint returns expected message."""
        response = await root()
        assert response == {"message": "Ditto Quant API", "version": ditto_version}

    @pytest.mark.asyncio
    async def test_health_check_endpoint(self):
        """Test health check endpoint returns ok status with real feature flags."""
        app.state.wave_scheduler = None
        app.state.runtime_paths = None
        response = await health_check(_make_request(path="/healthz"))
        assert response["status"] == "ok"
        assert response["service"] == "ditto-api"
        assert "timestamp" in response
        assert "prefect" not in response["features"]
        assert "observability" not in response["features"]
        assert response["features"]["scheduler"] is False
        assert response["features"]["backup"] is False

    @pytest.mark.asyncio
    async def test_get_status_endpoint(self):
        """Test get status endpoint returns system status with scheduler & backup."""
        app.state.wave_scheduler = None
        app.state.runtime_paths = None
        app.state.build_metadata = BuildMetadata(
            product_version="2026.9.4",
            git_sha="d" * 40,
            api_contract_version="v1",
            api_contract_sha256="a" * 64,
        )
        response = await get_status(_make_request())
        assert response["status"] == "running"
        assert response["version"] == ditto_version
        assert response["product_version"] == "2026.9.4"
        assert response["git_sha"] == "d" * 40
        assert response["api_contract_version"] == "v1"
        assert response["api_contract_sha256"] == "a" * 64
        assert "environment" in response
        assert response["features"]["data_collection"] is True
        assert response["features"]["data_validation"] is True
        assert response["scheduler"]["running"] is False
        assert response["backup"]["status"] == "never_run"

    @pytest.mark.asyncio
    async def test_get_status_fails_closed_without_verified_build_metadata(self):
        """The status route must not reconstruct cohort identity from ambient env."""
        if hasattr(app.state, "build_metadata"):
            del app.state.build_metadata

        with pytest.raises(RuntimeError, match="verified build metadata"):
            await get_status(_make_request())

    @pytest.mark.asyncio
    async def test_readiness_requires_initialized_usable_runtime_roots(
        self,
        tmp_path,
    ) -> None:
        """Readiness is stateful and verifies configured filesystem roots."""
        route = next(
            (
                candidate
                for candidate in system_routes.router.routes
                if isinstance(candidate, APIRoute) and candidate.path == "/readyz"
            ),
            None,
        )
        assert route is not None, "/readyz route is not registered"

        config_root = tmp_path / "config"
        state_root = tmp_path / "state"
        cache_root = tmp_path / "cache"
        for root_path in (
            config_root,
            state_root,
            cache_root,
            state_root / "workstation",
            state_root / "reference",
            state_root / "catalog",
        ):
            root_path.mkdir(parents=True, exist_ok=True)
        app.state.runtime_paths = RuntimePaths(
            config_root=config_root,
            state_root=state_root,
            cache_root=cache_root,
        )
        workstation_pool = SQLitePool(
            str(state_root / "workstation" / "workstation.sqlite")
        )
        ref_store = ReferenceStore(state_root)
        cat_store = LakeCatalogStore(state_root)
        probe = WaveCatchupProbe(ref_store, cat_store)
        alert_manager = AlertManager(TemplateEngine([tmp_path]), [])
        handles = RuntimeDatabaseHandles(
            workstation_pool=workstation_pool,
            reference_store=ref_store,
            catalog_store=cat_store,
            catchup_probe=probe,
            alert_manager=alert_manager,
        )
        scheduler = EmbeddedWaveScheduler(
            state_root=state_root,
            catchup_probe=probe,
            alert_manager=alert_manager,
            options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
        )
        scheduler.start()
        app.state.runtime_handles = handles
        app.state.wave_scheduler = scheduler
        app.state.runtime_initialized = True

        try:
            res_ok = await route.endpoint(_make_request(path="/readyz"))
            ok_checks = json.loads(res_ok.body)["checks"]
            assert res_ok.status_code == 200
            assert all(
                ok_checks[k]["ok"] is True
                for k in (
                    "config_root",
                    "state_root",
                    "workstation_db",
                    "reference_db",
                    "lake_catalog_db",
                    "scheduler",
                )
            )

            # Stopping scheduler flips /readyz to 503 not_ready
            scheduler.shutdown(wait=False)
            res_sched = await route.endpoint(_make_request(path="/readyz"))
            assert res_sched.status_code == 503
            assert json.loads(res_sched.body)["checks"]["scheduler"]["ok"] is False

            # Restart scheduler, then verify missing cache_root & uninitialized -> 503
            scheduler.start()
            cache_root.rmdir()
            res_cache = await route.endpoint(_make_request(path="/readyz"))
            assert res_cache.status_code == 503
            assert json.loads(res_cache.body)["checks"]["cache_root"]["ok"] is False

            cache_root.mkdir()
            app.state.runtime_initialized = False
            res_init = await route.endpoint(_make_request(path="/readyz"))
            assert res_init.status_code == 503
            assert json.loads(res_init.body)["checks"]["startup"]["ok"] is False
        finally:
            scheduler.shutdown(wait=False)
            workstation_pool.close_all()
            app.state.wave_scheduler = None
            app.state.runtime_handles = None


@pytest.mark.unit
class TestOpenAPIMaturity:
    """OpenAPI should expose capability maturity honestly."""

    def test_strategy_publish_surface_is_evidence_gated(self):
        """OpenAPI removes legacy publish routes and exposes Strategy v3 activate."""
        app.openapi_schema = None

        paths = app.openapi()["paths"]

        assert "/api/v1/strategies/{strategy_id}/publish" not in paths
        legacy_publish = "/api/v1/strategies/{strategy_id}/versions/{version}/publish"
        assert legacy_publish not in paths
        assert "/api/v1/strategies/v3/specs/{strategy_id}/activate" in paths

    def test_openapi_operations_include_maturity_extension(self):
        """Every documented operation carries x-ditto-maturity."""
        app.openapi_schema = None

        schema = app.openapi()
        missing: list[str] = []
        for path, methods in schema["paths"].items():
            for method, operation in methods.items():
                if method == "parameters":
                    continue
                if "x-ditto-maturity" not in operation:
                    missing.append(f"{method.upper()} {path}")

        assert missing == []

    def test_openapi_maturity_matches_route_scope(self):
        """Route maturity distinguishes initial-focus, experimental, infra and debug."""
        app.openapi_schema = None

        schema = app.openapi()

        assert (
            schema["paths"]["/api/v1/market/bars"]["post"]["x-ditto-maturity"]
            == "initial-focus"
        )
        manual_operation = schema["paths"]["/api/v1/manual/accounts"]["post"]
        assert manual_operation["x-ditto-maturity"] == "initial-focus"
        assert "Capability maturity: `initial-focus`" in manual_operation["description"]
        manual_tag = next(tag for tag in schema["tags"] if tag["name"] == "manual")
        assert manual_tag["x-ditto-maturity"] == "initial-focus"
        assert (
            schema["paths"]["/api/v1/macro/indicators"]["post"]["x-ditto-maturity"]
            == "experimental"
        )
        assert (
            "Capability maturity: `experimental`"
            in schema["paths"]["/api/v1/macro/indicators"]["post"]["description"]
        )
        assert (
            schema["paths"]["/api/v1/ingestion/status"]["get"]["x-ditto-maturity"]
            == "infrastructure"
        )
        assert (
            schema["paths"]["/api/v1/logs/test"]["get"]["x-ditto-maturity"] == "debug"
        )

    def test_openapi_operation_ids_are_frontend_contract_stable(self):
        """Generated clients should see stable tag-scoped method names."""
        app.openapi_schema = None

        schema = app.openapi()

        assert (
            schema["paths"]["/api/v1/backtests/runs"]["post"]["operationId"]
            == "backtests_trigger_backtest"
        )
        assert (
            schema["paths"]["/api/v1/market/bars"]["post"]["operationId"]
            == "market_post_bars"
        )
        assert (
            schema["paths"]["/api/v1/fx/bars"]["post"]["operationId"] == "fx_post_bars"
        )
        assert schema["paths"]["/"]["get"]["operationId"] == "system_root"

        operation_ids = [
            operation["operationId"]
            for methods in schema["paths"].values()
            for method, operation in methods.items()
            if method != "parameters"
        ]
        assert len(operation_ids) == len(set(operation_ids))
        assert not any("_api_v1_" in operation_id for operation_id in operation_ids)


@pytest.mark.unit
class TestTestLogsEndpoint:
    """Tests for test logs endpoint."""

    @pytest.mark.asyncio
    async def test_test_logs_endpoint_returns_expected_message(self):
        """Test test logs endpoint returns expected message."""
        # 环境检查已移到路由注册阶段，函数本身不再检查环境
        response = await generate_test_logs()
        assert response == {"message": "Test logs generated"}


@pytest.mark.unit
class TestLifespan:
    """Tests for application lifespan dependency resolution."""

    @pytest.mark.asyncio
    async def test_production_startup_rejects_missing_cohort_metadata(
        self,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Production must never start with development metadata fallbacks."""
        for name in (
            "DITTO_PRODUCT_VERSION",
            "DITTO_GIT_SHA",
            "DITTO_API_CONTRACT_VERSION",
            "DITTO_API_CONTRACT_SHA256",
        ):
            monkeypatch.delenv(name, raising=False)

        class FakeCoordinator:
            def initialize(self, **_kwargs):
                return {}

        class FakeContainer:
            def __init__(self) -> None:
                state_root = tmp_path / "state"
                config_root = tmp_path / "config"
                state_root.mkdir()
                config_root.mkdir()
                self.runtime_paths = RuntimePaths(
                    config_root=config_root,
                    state_root=state_root,
                    cache_root=tmp_path / "cache",
                )
                self.settings = Settings(
                    system=SystemSettings(environment=Environment.PRODUCTION),
                    observability=ObservabilitySettings(),
                )
                self.closed = False

            async def get(self, dependency_type):
                if dependency_type is ObservabilityLifecycle:
                    return object()
                if dependency_type is RuntimePaths:
                    return self.runtime_paths
                if dependency_type is ConfigInitCoordinator:
                    return FakeCoordinator()
                if dependency_type is DataStoreSettings:
                    return DataStoreSettings(data_root=self.runtime_paths.state_root)
                if dependency_type is Settings:
                    return self.settings
                raise AssertionError(f"Unexpected dependency: {dependency_type!r}")

            async def close(self) -> None:
                self.closed = True

        container = FakeContainer()
        test_app = FastAPI()
        test_app.state.dishka_container = container

        with pytest.raises(
            ValueError,
            match="production requires explicit valid cohort metadata",
        ):
            async with main_module.lifespan(test_app):
                pytest.fail("production lifespan yielded without cohort metadata")

        assert test_app.state.runtime_initialized is False
        assert container.closed is True

    @pytest.mark.asyncio
    async def test_lifespan_acquires_server_runtime_lock_before_startup_db_init(
        self,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An active restore LOCK_EX blocks lifespan before DB init providers run."""
        import fcntl

        from ditto_apps.registry.container import make_async_app_container
        from ditto_platform.foundation.storage.workstation_backup import (
            WorkstationRestoreLockError,
            server_runtime_lock_path,
        )

        config_root = tmp_path / "config"
        state_root = tmp_path / "fresh-state"
        cache_root = tmp_path / "cache"
        config_root.mkdir()
        state_root.mkdir()
        cache_root.mkdir()

        monkeypatch.setenv("DITTO_ENV", "testing")
        monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
        monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
        monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))

        lock_path = server_runtime_lock_path(state_root)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                test_app = FastAPI()
                test_app.state.dishka_container = make_async_app_container()
                with pytest.raises(WorkstationRestoreLockError):
                    async with main_module.lifespan(test_app):
                        pytest.fail(
                            "lifespan should not yield under active restore lock"
                        )
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

        assert not (state_root / "metadata" / "metadata.sqlite").exists()

    @pytest.mark.asyncio
    async def test_lifespan_closes_container_and_releases_lock_if_stop_services_raises(
        self,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """If _stop_runtime_services raises, container.close() and lock unlock run."""
        import fcntl
        from types import SimpleNamespace

        from ditto_platform.foundation.storage import server_runtime_lock_path

        events: list[str] = []

        class FakeCoordinator:
            def initialize(self, **_kwargs):
                return {}

        class FakeContainer:
            def __init__(self) -> None:
                state_root = tmp_path / "state"
                config_root = tmp_path / "config"
                state_root.mkdir()
                config_root.mkdir()
                self.runtime_paths = RuntimePaths(
                    config_root=config_root,
                    state_root=state_root,
                    cache_root=tmp_path / "cache",
                )
                self.settings = Settings(
                    system=SystemSettings(environment=Environment.TESTING),
                    observability=ObservabilitySettings(),
                )
                self.closed = False

            async def get(self, dependency_type):
                resolved = {
                    ObservabilityLifecycle: object(),
                    RuntimePaths: self.runtime_paths,
                    ConfigInitCoordinator: FakeCoordinator(),
                    DataStoreSettings: DataStoreSettings(
                        data_root=self.runtime_paths.state_root
                    ),
                    Settings: self.settings,
                    SQLitePool: object(),
                    RuntimeDatabaseHandles: SimpleNamespace(
                        catchup_probe=SimpleNamespace(latest_anomaly_id=lambda: 0),
                        alert_manager=None,
                    ),
                }
                if dependency_type in resolved:
                    return resolved[dependency_type]
                raise AssertionError(f"Unexpected dependency: {dependency_type!r}")

            async def close(self) -> None:
                events.append("container_close")
                self.closed = True

        async def _exploding_stop(*_args, **_kwargs) -> None:
            events.append("stop_services")
            raise RuntimeError("scheduler teardown boom")

        monkeypatch.setattr(main_module, "_stop_runtime_services", _exploding_stop)
        monkeypatch.setattr(
            main_module,
            "_start_embedded_scheduler",
            lambda **_kwargs: None,
        )
        monkeypatch.setattr(
            main_module,
            "recover_workbench_backtests",
            lambda **_kwargs: [],
        )

        container = FakeContainer()
        test_app = FastAPI()
        test_app.state.dishka_container = container

        with pytest.raises(RuntimeError, match="scheduler teardown boom"):
            async with main_module.lifespan(test_app):
                assert test_app.state.runtime_initialized is True

        assert container.closed is True
        assert events == ["stop_services", "container_close"]

        # Verify server runtime lock was released so LOCK_EX succeeds immediately.
        lock_path = server_runtime_lock_path(container.runtime_paths.state_root)
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
