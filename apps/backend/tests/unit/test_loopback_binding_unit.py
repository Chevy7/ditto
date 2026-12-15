"""Regression guards for unauthenticated bind addresses and single-process runtime."""

from __future__ import annotations

import inspect
import tomllib
from pathlib import Path

import ditto_apps.main as app_main
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[4]


def test_all_bundled_server_entrypoints_are_loopback_only_and_single_worker() -> None:
    """Unauthenticated local entrypoints bind loopback and run single-worker."""
    source = inspect.getsource(app_main)
    task_config = (PROJECT_ROOT / "Taskfile.yml").read_text(encoding="utf-8")
    normalized_task = " ".join(task_config.split())

    assert 'address="127.0.0.1:8000"' in source
    assert "--host 127.0.0.1 --port 8000 --workers 1" in normalized_task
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
    cors_origins = environment["DITTO_CORS_ORIGINS"]
    assert "http://127.0.0.1:8000" in cors_origins
    assert "http://localhost:8000" in cors_origins
    assert "*" not in cors_origins


def test_runtime_dependencies_replace_prefect_and_lupa_with_apscheduler() -> None:
    """Root pyproject declares APScheduler 3.11+ and removes Prefect/lupa."""
    workspace = tomllib.loads(
        (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    deps = workspace["project"]["dependencies"]

    assert any(d.lower().startswith("apscheduler>=3.11") for d in deps)
    assert not any(d.lower().startswith(("prefect", "lupa")) for d in deps)
