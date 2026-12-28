"""CLI rate_limit_profile env var & flag precedence tests (local-220)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from ditto_application.processes.ingestion.cli_facade import (
    LakeCliCredentials,
    _build_source_settings,
)
from ditto_apps.cli.commands import data as data_cli
from typer.testing import CliRunner


@dataclass(frozen=True)
class _FakeDoctorReport:
    ok: bool = True
    duration_ms: float = 12.5


@dataclass(frozen=True)
class _FakeGap:
    dataset_key: str = "eq_bar_daily"
    year: int = 2024
    error: str = "no published rows for open trading days"


@dataclass(frozen=True)
class _FakeBootstrapReport:
    healed_partitions: int = 0
    degraded_datasets: tuple[str, ...] = ()
    failed_partitions: tuple[_FakeGap, ...] = ()
    ok: bool = True
    calendar_days_synced: int = 10
    instruments_synced: int = 5
    completed_partitions: int = 2
    skipped_from_checkpoint: int = 1
    doctor_report: _FakeDoctorReport = _FakeDoctorReport()


@dataclass(frozen=True)
class _FakeWaveReport:
    wave: str = "wave1"
    target_date: date = date(2026, 4, 10)
    duration_ms: float = 15.0
    failed_datasets: tuple[str, ...] = ()
    skipped_datasets: tuple[str, ...] = ()
    backup_created: bool = False
    outcomes: tuple[Any, ...] = ()


class _FakeScheduler:
    def run_wave(self, wave: str, *, target_date: date) -> _FakeWaveReport:
        return _FakeWaveReport(wave=wave, target_date=target_date)


def _stub_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        data_cli,
        "resolve_runtime_secret",
        lambda env_name, *_a, **_k: "tok" if env_name == "TUSHARE_TOKEN" else None,
    )


def test_build_source_settings_defaults_free_and_respects_profile() -> None:
    default_settings = _build_source_settings(LakeCliCredentials(tushare_token="tok"))
    assert default_settings is not None
    assert default_settings.rate_limit_profile == "free"

    paid_settings = _build_source_settings(
        LakeCliCredentials(
            tushare_token="tok",
            http_base_url="https://t.xiaodefa.top/",
            rate_limit_profile="paid",
            fetch_lanes=5,
        )
    )
    assert paid_settings is not None
    assert paid_settings.rate_limit_profile == "paid"
    assert paid_settings.fetch_lanes == 5
    assert paid_settings.http_base_url == "https://t.xiaodefa.top/"
    assert default_settings.fetch_lanes == 2


def test_bootstrap_cli_keeps_doctor_result_separate_from_missing_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_secrets(monkeypatch)
    report = _FakeBootstrapReport(ok=False, failed_partitions=(_FakeGap(),))
    monkeypatch.setattr(
        data_cli,
        "run_cli_bootstrap",
        lambda **kwargs: (tmp_path / "ref.sqlite", report),
    )
    res = CliRunner().invoke(
        data_cli.app,
        [
            "bootstrap",
            "--start-year",
            "2024",
            "--end-year",
            "2024",
            "--data-root",
            str(tmp_path),
            "--state-root",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 1, res.output
    body = json.loads(res.stdout)
    assert body["doctor_ok"] is True
    assert body["ok"] is False
    assert body["failed_partitions"] == [
        {"dataset_key": "eq_bar_daily", "year": 2024, "error": _FakeGap.error}
    ]


def test_bootstrap_cli_fetch_lanes_precedence_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_secrets(monkeypatch)
    captured: list[LakeCliCredentials | None] = []

    def _fake_bootstrap(**kwargs: Any) -> tuple[Path, _FakeBootstrapReport]:
        captured.append(kwargs["credentials"])
        return tmp_path / "reference.sqlite", _FakeBootstrapReport()

    monkeypatch.setattr(data_cli, "run_cli_bootstrap", _fake_bootstrap)
    runner = CliRunner()
    base_args = [
        "bootstrap",
        "--start-year",
        "2024",
        "--end-year",
        "2024",
        "--data-root",
        str(tmp_path),
        "--state-root",
        str(tmp_path),
    ]

    monkeypatch.delenv("TUSHARE_FETCH_LANES", raising=False)
    res_default = runner.invoke(data_cli.app, base_args)
    assert res_default.exit_code == 0, res_default.output
    assert captured[-1] is not None
    assert captured[-1].fetch_lanes is None

    monkeypatch.setenv("TUSHARE_FETCH_LANES", "5")
    res_env = runner.invoke(data_cli.app, base_args)
    assert res_env.exit_code == 0, res_env.output
    assert captured[-1] is not None
    assert captured[-1].fetch_lanes == 5

    res_flag = runner.invoke(data_cli.app, [*base_args, "--fetch-lanes", "6"])
    assert res_flag.exit_code == 0, res_flag.output
    assert captured[-1] is not None
    assert captured[-1].fetch_lanes == 6

    monkeypatch.setenv("TUSHARE_FETCH_LANES", "99")
    res_invalid = runner.invoke(data_cli.app, base_args)
    assert res_invalid.exit_code != 0


def test_bootstrap_cli_rate_limit_profile_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_secrets(monkeypatch)
    captured: list[LakeCliCredentials | None] = []

    def _fake_bootstrap(**kwargs: Any) -> tuple[Path, _FakeBootstrapReport]:
        captured.append(kwargs["credentials"])
        return tmp_path / "reference.sqlite", _FakeBootstrapReport()

    monkeypatch.setattr(data_cli, "run_cli_bootstrap", _fake_bootstrap)
    runner = CliRunner()
    base_args = [
        "bootstrap",
        "--start-year",
        "2024",
        "--end-year",
        "2024",
        "--data-root",
        str(tmp_path),
        "--state-root",
        str(tmp_path),
    ]

    # 1. Neither env nor CLI flag -> None (defaults to "free" in DataSourceSettings).
    monkeypatch.delenv("TUSHARE_RATE_LIMIT_PROFILE", raising=False)
    res_default = runner.invoke(data_cli.app, base_args)
    assert res_default.exit_code == 0, res_default.output
    assert captured[-1] is not None
    assert captured[-1].rate_limit_profile is None

    # 2. Env var set -> forwarded to credentials.
    monkeypatch.setenv("TUSHARE_RATE_LIMIT_PROFILE", "paid")
    res_env = runner.invoke(data_cli.app, base_args)
    assert res_env.exit_code == 0, res_env.output
    assert captured[-1] is not None
    assert captured[-1].rate_limit_profile == "paid"

    # 3. CLI flag overrides env var.
    res_flag = runner.invoke(
        data_cli.app,
        [*base_args, "--rate-limit-profile", "official_15000"],
    )
    assert res_flag.exit_code == 0, res_flag.output
    assert captured[-1] is not None
    assert captured[-1].rate_limit_profile == "official_15000"


def test_wave_cli_forwards_rate_limit_profile_flag_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_secrets(monkeypatch)
    captured: list[LakeCliCredentials | None] = []

    def _fake_build_services(**kwargs: Any) -> tuple[Path, Any, Any, _FakeScheduler]:
        captured.append(kwargs["credentials"])
        return tmp_path / "reference.sqlite", None, None, _FakeScheduler()

    monkeypatch.setattr(data_cli, "build_cli_services", _fake_build_services)
    monkeypatch.setenv("TUSHARE_RATE_LIMIT_PROFILE", "paid")
    runner = CliRunner()
    res = runner.invoke(
        data_cli.app,
        [
            "wave",
            "--wave",
            "wave1",
            "--date",
            "2026-04-10",
            "--data-root",
            str(tmp_path),
            "--state-root",
            str(tmp_path),
            "--rate-limit-profile",
            "conservative",
        ],
    )
    assert res.exit_code == 0, res.output
    assert captured[-1] is not None
    assert captured[-1].rate_limit_profile == "conservative"
