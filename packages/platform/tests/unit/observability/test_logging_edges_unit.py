"""No-output and environment-fallthrough tests for logging configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import ditto_platform.foundation.observability.logging as logging_module
import pytest
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability.config import (
    EffectiveConfig,
    ObservabilityConfig,
)
from ditto_platform.foundation.observability.logging import configure_logging


@dataclass(frozen=True)
class _UnclassifiedEnvironment:
    is_development: bool = False
    is_production: bool = False
    is_testing: bool = False


@dataclass(frozen=True)
class _UnclassifiedConfig:
    log_dir: str
    environment: _UnclassifiedEnvironment = _UnclassifiedEnvironment()

    def get_effective_config(self) -> EffectiveConfig:
        return EffectiveConfig(
            log_level="INFO",
            log_format="console",
            log_to_console=False,
            log_to_file=False,
            assertions_enabled=False,
            verbose_logging=False,
            pytest_running=False,
        )


def test_testing_configuration_can_disable_both_logging_sinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = MagicMock()
    monkeypatch.setattr(logging_module, "_logger", log)
    config = ObservabilityConfig(
        environment=Environment.TESTING,
        log_dir=str(tmp_path / "logs"),
        pytest_running=False,
        log_to_console=False,
        log_to_file=False,
    )

    configure_logging(config)

    log.add.assert_not_called()
    log.info.assert_called_once_with("Logging configured for testing environment")


def test_unclassified_environment_emits_no_environment_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = MagicMock()
    monkeypatch.setattr(logging_module, "_logger", log)
    config = cast(
        ObservabilityConfig,
        _UnclassifiedConfig(log_dir=str(tmp_path / "logs")),
    )

    configure_logging(config)

    log.debug.assert_not_called()
    log.info.assert_not_called()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            RuntimeError("GET https://h.test/a?token=secret failed"),
            "GET https://h.test/a?<redacted> failed",
        ),
        (
            RuntimeError("proxy http://user:pw@h.test down"),
            "proxy http://<redacted>@h.test down",
        ),
        (
            RuntimeError("proxy http://user:p@ssw0rd@h.test/a down"),
            "proxy http://<redacted>@h.test/a down",
        ),
        (
            RuntimeError(
                "POST https://api.telegram.org/"
                "bot123456:ABC-DEF_secret/sendMessage failed"
            ),
            "POST https://api.telegram.org/bot<redacted>/sendMessage failed",
        ),
        (
            RuntimeError(
                "POST https://hooks.slack.com/services/T000/B000/SUPERSECRET failed"
            ),
            "POST https://hooks.slack.com/services/<redacted> failed",
        ),
        (
            RuntimeError(
                "POST https://open.feishu.cn/open-apis/"
                "bot/v2/hook/feishu-secret-token failed"
            ),
            "POST https://open.feishu.cn/open-apis/bot/v2/hook/<redacted> failed",
        ),
        (
            RuntimeError(
                "POST https://oapi.dingtalk.com/"
                "robot/send?access_token=DINGSECRET failed"
            ),
            "POST https://oapi.dingtalk.com/robot/send?<redacted> failed",
        ),
        (
            RuntimeError(
                "POST https://qyapi.weixin.qq.com/"
                "cgi-bin/webhook/v2/wx-secret-path failed"
            ),
            "POST https://qyapi.weixin.qq.com/cgi-bin/webhook/v2/<redacted> failed",
        ),
        (
            RuntimeError(
                "GET https://h.test/a?name=O'Reilly&key=fixture-only-value failed"
            ),
            "GET https://h.test/a?<redacted> failed",
        ),
        (ValueError("x" * 4000), "x" * 300),
    ],
)
def test_failure_detail_redacts_urls_and_bounds_the_text(
    error: Exception, expected: str
) -> None:
    assert logging_module.failure_detail(error) == expected


def test_failure_detail_keeps_a_longer_text_when_asked() -> None:
    """A schema mismatch names its columns only far into the message (local-157)."""
    assert (
        logging_module.failure_detail(ValueError("x" * 4000), limit=4000) == "x" * 4000
    )


def test_failure_detail_does_not_replace_the_error_with_its_own() -> None:
    class Unprintable(RuntimeError):
        def __str__(self) -> str:
            raise ValueError("no text")

    assert logging_module.failure_detail(Unprintable()) == "Unprintable"


def test_configure_logging_routes_console_to_stderr_and_bridges_stdlib(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Console logs go to stderr with extra fields; stdlib routes to Loguru."""
    import json
    import logging

    config = ObservabilityConfig(
        environment=Environment.DEVELOPMENT,
        log_dir=str(tmp_path / "logs"),
        log_format="console",
        log_level="INFO",
        log_to_console=True,
        log_to_file=True,
        pytest_running=False,
        verbose_logging=False,
    )
    try:
        configure_logging(config)
        logging_module.logger.info(
            "API request handled",
            event="http_request_completed",
            route="/api/v1/today/summary",
            status_code=200,
            duration_ms=12.4,
        )
        logging.getLogger("apscheduler.scheduler").warning(
            "Job missed grace window %s", "wave1"
        )
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "event=http_request_completed" in captured.err
        assert "route=/api/v1/today/summary" in captured.err
        assert "status_code=200" in captured.err
        assert "duration_ms=12.4" in captured.err
        assert "Job missed grace window wave1" in captured.err
        assert (tmp_path / "logs" / "ditto.log").exists()
        assert (tmp_path / "logs" / "ditto_error.log").exists()

        # JSON mode creates ditto_error.jsonl and bridges stdlib into JSONL
        json_dir = tmp_path / "json_logs"
        configure_logging(
            ObservabilityConfig(
                environment=Environment.PRODUCTION,
                log_dir=str(json_dir),
                log_format="json",
                log_level="INFO",
                log_to_console=True,
                log_to_file=True,
                pytest_running=False,
            )
        )
        logging.getLogger("apscheduler.scheduler").info("Bridged stdlib info")
        logging_module.logger.error("Boom error", event="test_error")
        captured_json = capsys.readouterr()
        assert captured_json.out == ""
        assert (json_dir / "ditto.jsonl").exists()
        assert (json_dir / "ditto_error.jsonl").exists()
        assert not (json_dir / "ditto_error.log").exists()

        entries = [
            json.loads(line)
            for line in (json_dir / "ditto.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        assert any(e["message"] == "Bridged stdlib info" for e in entries)
        err_entries = [
            json.loads(line)
            for line in (json_dir / "ditto_error.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        assert any(e["event"] == "test_error" for e in err_entries)
    finally:
        logging_module.logger.remove()


def test_configure_worker_logging_writes_isolated_worker_jsonl(
    tmp_path: Path,
) -> None:
    """configure_worker_logging writes JSONL with run_id to ditto_worker.jsonl."""
    import json

    log_dir = tmp_path / "worker_logs"
    try:
        worker_file = logging_module.configure_worker_logging(
            log_dir,
            environment=Environment.PRODUCTION,
            log_level="INFO",
        )
        assert worker_file == log_dir / "ditto_worker.jsonl"
        with logging_module.logger.contextualize(
            entrypoint="subprocess",
            run_id="run-worker-123",
            request_id="req-abc",
        ):
            logging_module.logger.info("Worker step done", event="worker_step_done")
        # Flush enqueue=True worker thread by removing sinks
        logging_module.logger.complete()
        lines = worker_file.read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
        match = next(r for r in records if r.get("event") == "worker_step_done")
        assert match["run_id"] == "run-worker-123"
        assert match["request_id"] == "req-abc"
        assert match["entrypoint"] == "subprocess"
    finally:
        logging_module.logger.remove()


def test_console_formatters_redact_secrets_in_exception_tracebacks() -> None:
    """Console verbose/compact sinks must redact URL secrets inside tracebacks."""
    from ditto_platform.foundation.observability.logging import (
        _console_compact_format,
        _console_verbose_format,
    )

    for fmt in (_console_verbose_format, _console_compact_format):
        captured: list[str] = []
        sink_id = logging_module.logger.add(
            captured.append, format=fmt, colorize=False, catch=False
        )
        try:
            try:
                raise RuntimeError(
                    "POST https://hooks.slack.com/services/T1/B2/SLACK_TOPSECRET"
                    "?key=QUERY_SECRET via http://u:PASS_SECRET@proxy.local "
                    "and https://api.telegram.org/bot12345:BOT_SECRET/sendMessage"
                )
            except RuntimeError:
                logging_module.logger.exception("Webhook blew up", event="boom")
        finally:
            logging_module.logger.remove(sink_id)

        output = "".join(captured)
        assert "SLACK_TOPSECRET" not in output
        assert "QUERY_SECRET" not in output
        assert "PASS_SECRET" not in output
        assert "BOT_SECRET" not in output
        assert "<redacted>" in output
        assert "RuntimeError:" in output


def test_worker_logging_reinit_after_configure_logging_and_thread_safety(
    tmp_path: Path,
) -> None:
    """configure_logging resets worker state; concurrent worker init is safe."""
    import json
    from concurrent.futures import ThreadPoolExecutor

    worker_dir = tmp_path / "wlogs"
    main_dir = tmp_path / "mlogs"
    try:
        worker_file = logging_module.configure_worker_logging(
            worker_dir, environment=Environment.PRODUCTION, log_level="INFO"
        )
        configure_logging(
            ObservabilityConfig(
                environment=Environment.PRODUCTION,
                log_dir=str(main_dir),
                log_to_console=False,
                log_to_file=True,
                pytest_running=False,
            )
        )
        # Re-initializing worker logging after configure_logging must reinstall sink
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [
                pool.submit(
                    logging_module.configure_worker_logging,
                    worker_dir,
                    environment=Environment.PRODUCTION,
                    log_level="INFO",
                )
                for _ in range(8)
            ]
            for fut in futs:
                assert fut.result() == worker_file

        logging_module.logger.info("Restored worker log", event="worker_restored")
        logging_module.logger.complete()
        records = [
            json.loads(line)
            for line in worker_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert any(r.get("event") == "worker_restored" for r in records)
    finally:
        logging_module.logger.remove()
