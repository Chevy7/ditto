"""Tests for `ditto serve` and CLI version/subcommand hygiene."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from ditto_apps.api.app_metadata import APP_VERSION
from ditto_apps.cli.main import app
from typer.testing import CliRunner

runner = CliRunner()


def test_ditto_version_reports_installed_app_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_apps.cli import main as cli_main

    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"ditto-cli v{APP_VERSION}"

    monkeypatch.setattr(cli_main, "APP_VERSION", "9.9.9-test")
    dynamic = runner.invoke(app, ["version"])
    assert dynamic.exit_code == 0
    assert dynamic.stdout.strip() == "ditto-cli v9.9.9-test"


def test_retired_dead_subcommands_are_not_registered() -> None:
    init_dq = runner.invoke(app, ["init", "dq"])
    assert init_dq.exit_code != 0
    assert "No such command" in (init_dq.stdout + init_dq.stderr)

    ops_factor_ic = runner.invoke(app, ["ops", "factor-ic"])
    assert ops_factor_ic.exit_code != 0
    assert "No such command" in (ops_factor_ic.stdout + ops_factor_ic.stderr)


def test_serve_validates_web_dist_workers_and_launches_single_worker_granian(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_apps.cli.commands import serve as serve_mod

    events: list[tuple[str, Any]] = []

    class FakeGranian:
        def __init__(self, target: str, **kwargs: Any) -> None:
            events.append(("init", (target, kwargs)))

        def serve(self) -> None:
            events.append(("serve", os.environ.get("DITTO_WEB_DIST_DIR")))

    monkeypatch.setattr(
        serve_mod,
        "preload_runtime_secrets",
        lambda: events.append(("preload", None)),
    )
    monkeypatch.setattr(serve_mod.granian, "Granian", FakeGranian)
    monkeypatch.delenv("DITTO_WEB_DIST_DIR", raising=False)

    # Reject multi-worker invocations fail-closed
    multi = runner.invoke(app, ["serve", "--workers", "2"])
    assert multi.exit_code == 2
    assert "single-worker" in (multi.stdout + multi.stderr).lower()

    # Reject invalid web-dist missing index.html
    empty_dist = tmp_path / "empty-dist"
    empty_dist.mkdir()
    bad_dist = runner.invoke(app, ["serve", "--web-dist", str(empty_dist)])
    assert bad_dist.exit_code == 2
    assert "index.html" in (bad_dist.stdout + bad_dist.stderr)

    # Valid web-dist resolves to absolute path, preloads secrets, starts Granian
    web_dist = tmp_path / "dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text("<html>Ditto</html>", encoding="utf-8")

    ok = runner.invoke(
        app,
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "18088",
            "--web-dist",
            str(web_dist),
        ],
    )
    assert ok.exit_code == 0, ok.stdout + ok.stderr
    assert events[0] == ("preload", None)
    assert events[1][0] == "init"
    target, kwargs = events[1][1]
    assert target == "ditto_apps.main:app"
    assert kwargs["address"] == "127.0.0.1"
    assert kwargs["port"] == 18088
    assert kwargs["workers"] == 1
    assert events[2] == ("serve", str(web_dist.resolve()))


def test_serve_blank_web_dist_never_exposes_cwd_and_rejects_relative_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_apps.cli.commands import serve as serve_mod

    cwd_with_index = tmp_path / "cwd-danger"
    cwd_with_index.mkdir()
    (cwd_with_index / "index.html").write_text("<html>CWD</html>", encoding="utf-8")
    monkeypatch.chdir(cwd_with_index)

    seen_env: list[str | None] = []

    class FakeGranian:
        def __init__(self, _target: str, **_kwargs: Any) -> None:
            pass

        def serve(self) -> None:
            seen_env.append(os.environ.get("DITTO_WEB_DIST_DIR"))

    monkeypatch.setattr(serve_mod, "preload_runtime_secrets", lambda: None)
    monkeypatch.setattr(serve_mod.granian, "Granian", FakeGranian)

    # Whitespace DITTO_WEB_DIST_DIR leaves static hosting disabled (never mounts CWD)
    monkeypatch.setenv("DITTO_WEB_DIST_DIR", "   ")
    ws_env = runner.invoke(app, ["serve"])
    assert ws_env.exit_code == 0, ws_env.stdout + ws_env.stderr
    assert seen_env == ["   "]

    # Relative DITTO_WEB_DIST_DIR fails closed
    monkeypatch.setenv("DITTO_WEB_DIST_DIR", "apps/web/dist")
    rel_env = runner.invoke(app, ["serve"])
    assert rel_env.exit_code == 2
    assert "absolute" in (rel_env.stdout + rel_env.stderr).lower()

    # Blank --web-dist CLI flags fail closed without resolving to CWD
    monkeypatch.delenv("DITTO_WEB_DIST_DIR", raising=False)
    for blank in ("", "   "):
        res = runner.invoke(app, ["serve", "--web-dist", blank])
        assert res.exit_code == 2
        assert "blank" in (res.stdout + res.stderr).lower()


def test_serve_defaults_to_port_8100_and_honors_env_and_flag_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_apps.cli.commands import serve as serve_mod

    recorded_ports: list[int] = []

    class FakeGranian:
        def __init__(self, _target: str, **kwargs: Any) -> None:
            recorded_ports.append(int(kwargs["port"]))

        def serve(self) -> None:
            pass

    monkeypatch.setattr(serve_mod, "preload_runtime_secrets", lambda: None)
    monkeypatch.setattr(serve_mod.granian, "Granian", FakeGranian)
    monkeypatch.delenv("DITTO_WEB_DIST_DIR", raising=False)
    monkeypatch.delenv("DITTO_PORT", raising=False)

    # Default port is 8100 (dedicated workstation port avoiding GoalX on 8000)
    default_res = runner.invoke(app, ["serve"])
    assert default_res.exit_code == 0, default_res.stdout + default_res.stderr
    assert recorded_ports == [8100]

    # DITTO_PORT overrides the default port
    monkeypatch.setenv("DITTO_PORT", "8250")
    env_res = runner.invoke(app, ["serve"])
    assert env_res.exit_code == 0, env_res.stdout + env_res.stderr
    assert recorded_ports == [8100, 8250]

    # Explicit --port overrides DITTO_PORT
    flag_res = runner.invoke(app, ["serve", "--port", "8350"])
    assert flag_res.exit_code == 0, flag_res.stdout + flag_res.stderr
    assert recorded_ports == [8100, 8250, 8350]

    # Empty DITTO_PORT falls back to default 8100
    monkeypatch.setenv("DITTO_PORT", "")
    empty_res = runner.invoke(app, ["serve"])
    assert empty_res.exit_code == 0, empty_res.stdout + empty_res.stderr
    assert recorded_ports == [8100, 8250, 8350, 8100]

    # Invalid or out-of-range DITTO_PORT fails closed without launching Granian
    for bad_port in ("abc", "0", "65536"):
        monkeypatch.setenv("DITTO_PORT", bad_port)
        bad_res = runner.invoke(app, ["serve"])
        assert bad_res.exit_code == 2, (bad_port, bad_res.exit_code)
    assert recorded_ports == [8100, 8250, 8350, 8100]
