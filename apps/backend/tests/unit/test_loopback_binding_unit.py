"""Regression guards for unauthenticated bind addresses and single-process runtime."""

from __future__ import annotations

import hashlib
import inspect
import re
import tomllib
from pathlib import Path

import ditto_apps.main as app_main
import pytest
import yaml
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import DEFAULT_WORKSTATION_PORT, resolve_cors_origins

PROJECT_ROOT = Path(__file__).resolve().parents[4]


def test_all_bundled_server_entrypoints_are_loopback_only_and_single_worker() -> None:
    """Unauthenticated local entrypoints bind loopback and run single-worker."""
    source = inspect.getsource(app_main)
    task_config = (PROJECT_ROOT / "Taskfile.yml").read_text(encoding="utf-8")
    normalized_task = " ".join(task_config.split())

    assert DEFAULT_WORKSTATION_PORT == 8100
    main_block = source.split('if __name__ == "__main__":', 1)[1]
    assert 'address="127.0.0.1"' in main_block
    assert "resolve_workstation_port()" in main_block
    assert main_block.index("resolve_workstation_port()") < main_block.index(
        "preload_runtime_secrets()"
    )
    assert "workers=1" in main_block
    assert 'address="127.0.0.1:8000"' not in source
    assert 'address="127.0.0.1:8100"' not in source
    assert "--host 127.0.0.1 --port 8100 --workers 1" in normalized_task
    assert "--workers 4" not in normalized_task
    assert "0.0.0.0" not in source  # noqa: S104 - forbidden bind assertion
    assert "0.0.0.0" not in task_config  # noqa: S104 - forbidden bind assertion


def test_all_compose_published_ports_are_loopback_only() -> None:
    """Container-internal listeners may communicate, but host ports stay local."""
    compose_paths = (PROJECT_ROOT / "deploy" / "docker" / "docker-compose.yml",)

    published_ports: list[str] = []
    for compose_path in compose_paths:
        compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        for service in compose["services"].values():
            published_ports.extend(str(port) for port in service.get("ports", ()))

    assert published_ports
    assert all(port.startswith("127.0.0.1:") for port in published_ports)
    assert "127.0.0.1:${DITTO_HOST_PORT:-8100}:8000" in published_ports


def test_container_runtime_uses_single_worker_embedded_scheduler() -> None:
    """Dockerfile and docker-compose converge to one single-worker service."""
    dockerfile = (PROJECT_ROOT / "deploy" / "docker" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    compose = yaml.safe_load(
        (PROJECT_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
    )

    assert '"--host", "0.0.0.0"' in dockerfile
    assert '"--workers", "1"' in dockerfile
    assert '"--workers", "4"' not in dockerfile
    assert "COPY --from=debian-libraries /usr/lib /lib" not in dockerfile
    assert "ARG ENVIRONMENT=development" in dockerfile
    assert set(compose["services"]) == {"ditto"}
    service_command = compose["services"]["ditto"]["command"]
    assert service_command[0] == "serve"
    host_index = service_command.index("--host")
    assert service_command[host_index + 1] == "0.0.0.0"  # noqa: S104 - bridge bind
    workers_index = service_command.index("--workers")
    assert service_command[workers_index + 1] == "1"


def test_container_runtime_roots_and_readiness_match_application_contract() -> None:
    """Deployment must provide exact runtime roots and use the real readiness gate."""
    dockerfile = (PROJECT_ROOT / "deploy" / "docker" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    compose = yaml.safe_load(
        (PROJECT_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
    )

    expected_roots = {
        "DITTO_CONFIG_ROOT": "/opt/ditto",
        "DITTO_STATE_ROOT": "/var/lib/ditto",
        "DITTO_CACHE_ROOT": "/var/cache/ditto",
        "DITTO_LOG_DIR": "/var/log/ditto",
        "DITTO_WEB_DIST_DIR": "/opt/ditto/web",
    }
    for name, value in expected_roots.items():
        assert f"{name}={value}" in dockerfile
    assert "/var/lib/ditto/state" not in dockerfile
    assert "DITTO_DATA_ROOT" not in dockerfile
    assert "/readyz" in dockerfile

    service = compose["services"]["ditto"]
    environment = service["environment"]
    for name, value in expected_roots.items():
        assert environment[name] == value
    assert "DITTO_DATA_ROOT" not in environment
    assert "PREFECT_API_URL" not in environment
    assert "/readyz" in " ".join(service["healthcheck"]["test"])
    assert "http://127.0.0.1:8000/readyz" in " ".join(service["healthcheck"]["test"])
    assert service["healthcheck"]["start_period"] == "20s"
    assert service["cap_drop"] == ["ALL"]
    cors_origins = environment["DITTO_CORS_ORIGINS"]
    assert cors_origins == (
        "${DITTO_CORS_ORIGINS:-"
        "http://127.0.0.1:${DITTO_HOST_PORT:-8100},"
        "http://localhost:${DITTO_HOST_PORT:-8100}}"
    )
    assert "*" not in cors_origins

    # Verify DITTO_HOST_PORT interpolation keeps CORS in lockstep with host port
    default_expr = cors_origins.removeprefix("${DITTO_CORS_ORIGINS:-").removesuffix("}")
    default_expanded = default_expr.replace("${DITTO_HOST_PORT:-8100}", "8100")
    assert resolve_cors_origins({"DITTO_CORS_ORIGINS": default_expanded}) == (
        "http://127.0.0.1:8100",
        "http://localhost:8100",
    )
    overridden_expanded = default_expr.replace("${DITTO_HOST_PORT:-8100}", "8200")
    overridden_origins = resolve_cors_origins(
        {"DITTO_CORS_ORIGINS": overridden_expanded}
    )
    assert overridden_origins == (
        "http://127.0.0.1:8200",
        "http://localhost:8200",
    )
    assert all("8100" not in origin for origin in overridden_origins)


def test_runtime_dependencies_replace_prefect_and_lupa_with_apscheduler() -> None:
    """Root pyproject declares APScheduler 3.11+ and removes Prefect/lupa."""
    workspace = tomllib.loads(
        (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    deps = workspace["project"]["dependencies"]

    assert any(d.lower().startswith("apscheduler>=3.11") for d in deps)
    assert not any(d.lower().startswith(("prefect", "lupa")) for d in deps)


def test_dockerfile_default_dev_build_args_boot_while_production_fails_closed() -> None:
    """Default local Dockerfile ARGs must boot in dev mode without cohort overrides."""
    dockerfile = (PROJECT_ROOT / "deploy" / "docker" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    args: dict[str, str] = {}
    for line in dockerfile.splitlines():
        if m := re.match(r"^ARG\s+([A-Z0-9_]+)=(.*)$", line.strip()):
            args[m.group(1)] = m.group(2)

    assert args["ENVIRONMENT"] == "development"
    assert args["DITTO_API_CONTRACT_SHA256"] == ""

    contract_sha = hashlib.sha256(
        (PROJECT_ROOT / "contracts" / "openapi" / "v1.json").read_bytes()
    ).hexdigest()
    dev_meta = BuildMetadata.from_environment(
        args,
        generated_contract_sha256=contract_sha,
        production=False,
    )
    assert dev_meta.api_contract_sha256 == contract_sha

    with pytest.raises(ValueError, match="production requires explicit valid cohort"):
        BuildMetadata.from_environment(
            args,
            generated_contract_sha256=contract_sha,
            production=True,
        )
