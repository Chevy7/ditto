"""Regression guards for unauthenticated API bind addresses."""

from __future__ import annotations

import inspect
import tomllib
from pathlib import Path

import ditto_apps.jobs.container_runner as job_runner
import ditto_apps.main as app_main
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[4]


def test_all_bundled_server_entrypoints_are_loopback_only() -> None:
    """Unauthenticated development and direct entrypoints must not bind externally."""
    source = inspect.getsource(app_main)
    task_config = (PROJECT_ROOT / "Taskfile.yml").read_text(encoding="utf-8")

    assert 'address="127.0.0.1:8000"' in source
    assert "--host 127.0.0.1 --port 8000" in " ".join(task_config.split())
    assert "0.0.0.0" not in source  # noqa: S104 - forbidden bind assertion
    assert "0.0.0.0" not in task_config  # noqa: S104 - forbidden bind assertion


def test_all_compose_published_ports_are_loopback_only() -> None:
    """Container-internal listeners may communicate, but host ports stay local."""
    compose_paths = (
        PROJECT_ROOT / "deploy" / "docker" / "docker-compose.yml",
        PROJECT_ROOT / "deploy" / "observability" / "docker-compose.yml",
    )

    published_ports: list[str] = []
    for compose_path in compose_paths:
        compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        for service in compose["services"].values():
            published_ports.extend(str(port) for port in service.get("ports", ()))

    assert published_ports
    assert all(port.startswith("127.0.0.1:") for port in published_ports)


def test_container_listeners_use_bridge_interface_behind_loopback_publication() -> None:
    """Container services must be reachable through the bridge, not the host LAN."""
    dockerfile = (PROJECT_ROOT / "deploy" / "docker" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    compose = yaml.safe_load(
        (PROJECT_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
    )

    assert '"--host", "0.0.0.0"' in dockerfile
    api_command = compose["services"]["ditto-api"]["command"]
    host_index = api_command.index("--host")
    assert api_command[host_index + 1] == "0.0.0.0"  # noqa: S104 - bridge bind
    server_command = job_runner.build_server_command()
    job_host_index = server_command.index("--host")
    assert server_command[job_host_index + 1] == "0.0.0.0"  # noqa: S104 - bridge bind


def test_prefect_job_uses_distroless_python_container_runner() -> None:
    """Distroless image has no /bin/sh; ditto-job must launch Python runner directly."""
    compose = yaml.safe_load(
        (PROJECT_ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
    )
    job = compose["services"]["ditto-job"]

    assert job["entrypoint"] == [
        "/usr/local/bin/python",
        "-m",
        "ditto_apps.jobs.container_runner",
    ]
    assert job["command"] == ["--pool", "${DITTO_PREFECT_WORK_POOL:-default}"]
    assert job_runner.build_server_command()[1:] == [
        "-m",
        "prefect",
        "server",
        "start",
        "--host",
        "0.0.0.0",  # noqa: S104 - bridge bind behind loopback publication
        "--port",
        "4200",
    ]
    assert job_runner.build_worker_command(pool="default")[1:] == [
        "-m",
        "prefect",
        "worker",
        "start",
        "--pool",
        "default",
    ]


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
        "DITTO_STATE_ROOT": "/var/lib/ditto/state",
        "DITTO_CACHE_ROOT": "/var/cache/ditto",
    }
    for name, value in expected_roots.items():
        assert f"{name}={value}" in dockerfile
    assert "DITTO_DATA_ROOT" not in dockerfile
    assert "/readyz" in dockerfile
    for service_name in ("ditto-api", "ditto-job"):
        environment = compose["services"][service_name]["environment"]
        for name, value in expected_roots.items():
            assert environment[name] == value
        assert "DITTO_DATA_ROOT" not in environment

    api = compose["services"]["ditto-api"]
    assert "/readyz" in " ".join(api["healthcheck"]["test"])
    cors_origins = api["environment"]["DITTO_CORS_ORIGINS"]
    assert "http://127.0.0.1:5173" in cors_origins
    assert "http://localhost:5173" in cors_origins
    assert "*" not in cors_origins


def test_local_prefect_runbook_is_loopback_only() -> None:
    """Bare-metal instructions must not expose unauthenticated Prefect."""
    operations_manual = (PROJECT_ROOT / "docs" / "ops-manual.md").read_text(
        encoding="utf-8"
    )

    assert "prefect server start --host 127.0.0.1 &" in operations_manual
    assert "prefect server start --host 0.0.0.0" not in operations_manual


def test_local_prefect_memory_runtime_declares_lua_dependency() -> None:
    """Prefect's in-memory Docket backend requires fakeredis Lua support."""
    workspace = tomllib.loads(
        (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert "lupa>=2.1,<3" in workspace["project"]["dependencies"]
