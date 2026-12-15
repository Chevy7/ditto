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
