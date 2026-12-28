"""日志配置模块。"""

from __future__ import annotations

import inspect
import logging
import os
import re
import sys
import threading
import traceback
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ditto_platform.foundation._loguru_facade import logger as _logger
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.primitives.json_codec import json_dumps

from .config import ObservabilityConfig


def _resolve_log_dir(config: ObservabilityConfig) -> Path:
    """解析日志目录路径。"""
    log_dir = Path(config.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


_RESERVED_LOG_KEYS = frozenset(
    {"timestamp", "level", "logger", "function", "line", "message", "exception"}
)
_SERIALIZED_EXTRA_KEY = "_ditto_serialized_json"
_CONSOLE_EXTRA_KEY = "_ditto_console_extra"
_CONSOLE_EXCEPTION_KEY = "_ditto_console_exception"
_INTERNAL_EXTRA_KEYS = frozenset(
    {_SERIALIZED_EXTRA_KEY, _CONSOLE_EXTRA_KEY, _CONSOLE_EXCEPTION_KEY}
)
_NOISY_THIRD_PARTY_LOGGERS = ("httpx", "httpcore")
_WORKER_DEFAULT_ROTATION_BYTES = 20 * 1024 * 1024
_WORKER_DEFAULT_RETENTION_FILES = 5
_LOGGING_LOCK = threading.Lock()

# 异常原文会进入可导出的留证。抹掉 URL 可能带出的敏感片段：
# 查询串（FRED/企微/钉钉密钥）、代理用户信息、Telegram Bot 路径令牌与 Webhook 路径密钥。
# 孤立的代理项会让 UTF-8 JSON 编码拒绝整条事件。
# Apostrophes are legal URL characters. Discard the full query before truncation.
_QUERY_STRING = re.compile(r"\?\S+")
_URL_USERINFO = re.compile(r"//[^/\s]*@")
_TELEGRAM_BOT_PATH = re.compile(r"/bot[^/\s'\"<>]+")
_WEBHOOK_PATH_SECRET = re.compile(
    r"/(services|hooks|hook|webhook/v2|robot/send)/[^\s'\"<>?]+"
)
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
_SENSITIVE_HTTPX_QUERY_PARAM = re.compile(
    r"(?i)([?&](?:api_key|apikey|token|access_token|key)=)[^&\s\"']+"
)


class _HttpxQueryRedactionFilter(logging.Filter):
    """Redact API-key query parameters emitted by httpx's stdlib logger."""

    @staticmethod
    def _scrub_value(value: object) -> object:
        rendered = str(value)
        if not _SENSITIVE_HTTPX_QUERY_PARAM.search(rendered):
            return value
        return _SENSITIVE_HTTPX_QUERY_PARAM.sub(r"\1<redacted>", rendered)

    def filter(self, record: logging.LogRecord) -> bool:
        if (
            isinstance(record.msg, str)
            and isinstance(record.args, tuple)
            and record.args
        ):
            try:
                formatted = record.msg % record.args
            except (TypeError, ValueError):
                formatted = record.msg
            if _SENSITIVE_HTTPX_QUERY_PARAM.search(formatted):
                record.msg = _SENSITIVE_HTTPX_QUERY_PARAM.sub(
                    r"\1<redacted>", formatted
                )
                record.args = ()
                return True
        if isinstance(record.msg, str) and _SENSITIVE_HTTPX_QUERY_PARAM.search(
            record.msg
        ):
            record.msg = _SENSITIVE_HTTPX_QUERY_PARAM.sub(r"\1<redacted>", record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._scrub_value(v) for v in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: self._scrub_value(v) for k, v in record.args.items()}
        return True


def install_httpx_redaction_filter() -> None:
    """Attach idempotent credential redaction filter to the ``httpx`` logger."""
    httpx_logger = logging.getLogger("httpx")
    if not any(isinstance(f, _HttpxQueryRedactionFilter) for f in httpx_logger.filters):
        httpx_logger.addFilter(_HttpxQueryRedactionFilter())


def _redact_sensitive_text(text: str) -> str:
    """Erase lone surrogates, URL queries, userinfo, and webhook/bot path tokens."""
    detail = _LONE_SURROGATE.sub("\ufffd", text)
    detail = _QUERY_STRING.sub("?<redacted>", detail)
    detail = _URL_USERINFO.sub("//<redacted>@", detail)
    detail = _TELEGRAM_BOT_PATH.sub("/bot<redacted>", detail)
    return _WEBHOOK_PATH_SECRET.sub(r"/\1/<redacted>", detail)


class InterceptHandler(logging.Handler):
    """Bridge Python stdlib ``logging`` records into Loguru with caller frame depth."""

    def emit(self, record: logging.LogRecord) -> None:
        """Forward one stdlib ``LogRecord`` to the active Loguru logger."""
        try:
            level: str | int = _logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame = inspect.currentframe()
        depth = 0
        while frame is not None:
            filename = frame.f_code.co_filename
            is_logging_frame = filename == logging.__file__ or (
                filename == __file__ and frame.f_code.co_name == "emit"
            )
            if depth > 0 and not is_logging_frame:
                break
            frame = frame.f_back
            depth += 1

        _logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


def _install_stdlib_intercept(*, log_level: str) -> None:
    """Route stdlib logging (apscheduler, granian, httpx, etc.) into Loguru."""
    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
    noisy_level = logging.DEBUG if log_level.upper() == "DEBUG" else logging.WARNING
    for name in _NOISY_THIRD_PARTY_LOGGERS:
        third_party = logging.getLogger(name)
        third_party.handlers.clear()
        third_party.propagate = True
        third_party.setLevel(noisy_level)


def _format_exception_traceback(exc: object) -> str:
    """Format a loguru RecordException into full multi-frame traceback text."""
    exc_type = getattr(exc, "type", None)
    exc_value = getattr(exc, "value", None)
    exc_tb = getattr(exc, "traceback", None)
    if exc_type is not None:
        return "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    if exc_tb is not None:
        return "".join(traceback.format_tb(exc_tb))
    return ""


def _build_log_record(record: dict[str, Any]) -> dict[str, Any]:
    """
    从 loguru record wrapper 构建 JSON log entry.

    loguru 在运行时传递的 record 是一个 wrapper dict，
    包含 ``"record"``（Record TypedDict）和 ``"extra"`` 键。
    """
    rec = record["record"]
    extra = record["extra"]

    log_entry: dict[str, Any] = {
        "timestamp": datetime.fromtimestamp(
            rec["time"].timestamp(), tz=UTC
        ).isoformat(),
        "level": rec["level"].name,
        "logger": rec["name"],
        "function": rec["function"],
        "line": rec["line"],
        "message": rec["message"],
    }

    colliding: dict[str, Any] = {}
    for key, value in extra.items():
        if key in _INTERNAL_EXTRA_KEYS:
            continue
        if key in _RESERVED_LOG_KEYS:
            colliding[key] = value
        else:
            log_entry[key] = value
    if colliding:
        existing_extra = log_entry.get("extra")
        if isinstance(existing_extra, dict):
            log_entry["extra"] = {**existing_extra, **colliding}
        else:
            log_entry["extra"] = colliding

    if rec["exception"]:
        exc = rec["exception"]
        exc_type = exc.type
        raw_value = str(exc.value)
        log_entry["exception"] = {
            "type": (
                exc_type.__name__ if exc_type is not None else type(exc.value).__name__
            ),
            "value": _redact_sensitive_text(raw_value),
            "traceback": _redact_sensitive_text(_format_exception_traceback(exc)),
        }

    return log_entry


def _json_formatter(record: dict[str, Any]) -> str:
    """JSON 格式化函数 — 将 loguru record 转为规范 RFC 8259 JSONL."""
    log_entry = _build_log_record(record)
    return json_dumps(log_entry, default=str, append_newline=True)


# Loguru 类型桩定义 FormatFunction = Callable[[Record], str]，
# 但运行时实际传递的 record 是一个 wrapper dict。
# 使用 Any 类型注解使 pyright 接受任意类型，
# 同时避免 ANN401（变量注解不在 ANN401 检查范围）。
# 注意：Loguru 对多个 sink 共享同一个 record["extra"] 字典，_build_log_record 会过滤
# _SERIALIZED_EXTRA_KEY；Ditto 当前非 JSON sink 均不输出 {extra}。
def _loguru_json_format(record: dict[str, Any]) -> str:
    """将 JSONL 存入 extra 并返回常量模板，避免 Loguru Colorizer 误解析 <...> 标签。"""
    record["extra"][_SERIALIZED_EXTRA_KEY] = _json_formatter(
        {"record": record, "extra": record["extra"]}
    )
    return f"{{extra[{_SERIALIZED_EXTRA_KEY}]}}"


_json_log_format: Any = _loguru_json_format


def _format_console_extra(extra: dict[str, Any]) -> str:
    """Render non-internal extra fields as compact ``key=value`` pairs."""
    pairs = [
        f"{key}={value}"
        for key, value in extra.items()
        if key not in _INTERNAL_EXTRA_KEYS and value is not None
    ]
    return f" | {' '.join(pairs)}" if pairs else ""


_CONSOLE_VERBOSE_TEMPLATE = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
    f"<level>{{message}}</level>{{extra[{_CONSOLE_EXTRA_KEY}]}}\n"
    f"{{extra[{_CONSOLE_EXCEPTION_KEY}]}}"
)
_CONSOLE_COMPACT_TEMPLATE = (
    "{time:YYYY-MM-DD HH:mm:ss} | "
    "{level: <8} | "
    "{name}:{function}:{line} | "
    f"{{message}}{{extra[{_CONSOLE_EXTRA_KEY}]}}\n"
    f"{{extra[{_CONSOLE_EXCEPTION_KEY}]}}"
)


def _format_console_record(record: dict[str, Any], template: str) -> str:
    """Attach compact extra fields and redacted exception text to a console record."""
    record["extra"][_CONSOLE_EXTRA_KEY] = _format_console_extra(record["extra"])
    exc = record.get("exception")
    record["extra"][_CONSOLE_EXCEPTION_KEY] = (
        _redact_sensitive_text(_format_exception_traceback(exc))
        if exc is not None
        else ""
    )
    return template


def _loguru_console_verbose(record: dict[str, Any]) -> str:
    """Format console log record (verbose) with compact extra & redacted traceback."""
    return _format_console_record(record, _CONSOLE_VERBOSE_TEMPLATE)


def _loguru_console_compact(record: dict[str, Any]) -> str:
    """Format console log record (compact) with compact extra & redacted traceback."""
    return _format_console_record(record, _CONSOLE_COMPACT_TEMPLATE)


_console_verbose_format: Any = _loguru_console_verbose
_console_compact_format: Any = _loguru_console_compact


def configure_logging(config: ObservabilityConfig) -> None:
    """配置 Loguru 日志系统并桥接标准库 ``logging``。"""
    global _WORKER_LOGGING_STATE  # noqa: PLW0603 - synchronized with worker init
    effective = config.get_effective_config()

    with _LOGGING_LOCK:
        _WORKER_LOGGING_STATE = None
        _logger.remove()

        if effective.pytest_running:
            return

        log_dir = _resolve_log_dir(config)
        console_format = (
            _console_verbose_format
            if effective.verbose_logging
            else _console_compact_format
        )

        if effective.log_to_console:
            if effective.log_format == "json":
                _logger.add(
                    sys.stderr,
                    format=_json_log_format,
                    level=effective.log_level,
                    colorize=False,
                )
            else:
                _logger.add(
                    sys.stderr,
                    format=console_format,
                    level=effective.log_level,
                    colorize=effective.verbose_logging,
                )

        if effective.log_to_file:
            is_json_file = (
                effective.log_format == "json" or config.environment.is_production
            )
            file_format = _json_log_format if is_json_file else console_format
            log_file = log_dir / ("ditto.jsonl" if is_json_file else "ditto.log")
            _logger.add(
                log_file,
                format=file_format,
                level=effective.log_level,
                rotation=config.log_rotation_bytes,
                retention=config.log_retention_files,
                compression="gz",
                serialize=False,
            )

            error_log_file = log_dir / (
                "ditto_error.jsonl" if is_json_file else "ditto_error.log"
            )
            _logger.add(
                error_log_file,
                level="ERROR",
                format=file_format,
                rotation=config.log_rotation_bytes,
                retention=config.log_retention_files,
                compression="gz",
                serialize=False,
            )

        _install_stdlib_intercept(log_level=effective.log_level)

    if config.environment.is_development:
        _logger.debug("Logging configured for development environment")
    elif config.environment.is_production:
        _logger.info("Logging configured for production environment")
    elif config.environment.is_testing:
        _logger.info("Logging configured for testing environment")


_WORKER_LOGGING_STATE: tuple[int, Path, str, str] | None = None


def configure_worker_logging(
    log_dir: Path,
    *,
    environment: Environment,
    log_level: str | None = None,
    log_filename: str = "ditto_worker.jsonl",
) -> Path:
    """
    Idempotently configure logging inside a ``spawn`` subprocess worker.

    Writes structured JSONL to an isolated worker file (default
    ``ditto_worker.jsonl``, ``enqueue=True``, ``watch=True``, bounded
    ``20 MiB x 5`` ``.gz`` rotation) alongside a ``sys.stderr`` diagnostic
    sink, avoiding multi-process contention on the main server's ``ditto.jsonl``.
    """
    global _WORKER_LOGGING_STATE  # noqa: PLW0603 - per-process idempotent init
    resolved_dir = log_dir.expanduser().resolve(strict=False)
    resolved_dir.mkdir(parents=True, exist_ok=True)
    effective_level = (
        log_level
        or ObservabilityConfig(environment=environment).get_effective_config().log_level
    )
    worker_log_file = resolved_dir / log_filename
    state_key = (os.getpid(), resolved_dir, effective_level, log_filename)

    with _LOGGING_LOCK:
        existing_handlers = getattr(getattr(_logger, "_core", None), "handlers", None)
        if state_key == _WORKER_LOGGING_STATE and existing_handlers:
            return worker_log_file

        _logger.remove()
        _logger.add(
            sys.stderr,
            format=(
                _console_verbose_format
                if environment.is_development
                else _console_compact_format
            ),
            level=effective_level,
            colorize=False,
        )
        _logger.add(
            worker_log_file,
            format=_json_log_format,
            level=effective_level,
            rotation=_WORKER_DEFAULT_ROTATION_BYTES,
            retention=_WORKER_DEFAULT_RETENTION_FILES,
            compression="gz",
            enqueue=True,
            watch=True,
            serialize=False,
        )
        _install_stdlib_intercept(log_level=effective_level)
        _WORKER_LOGGING_STATE = state_key
    return worker_log_file


_CURRENT_REQUEST_ID: ContextVar[str | None] = ContextVar(
    "ditto_current_request_id", default=None
)


def current_request_id() -> str | None:
    """Return the active inbound HTTP ``request_id`` bound in this async context."""
    return _CURRENT_REQUEST_ID.get()


@contextmanager
def bind_request_id(request_id: str | None) -> Generator[None]:
    """Bind ``request_id`` in the current contextvar scope and restore on exit."""
    token = _CURRENT_REQUEST_ID.set(request_id)
    try:
        yield
    finally:
        _CURRENT_REQUEST_ID.reset(token)


logger = _logger


def failure_detail(error: BaseException | str, *, limit: int = 300) -> str:
    """异常和上游消息先脱敏，再保留至多 limit 个字符。"""
    try:
        text = str(error)
    except Exception:  # 留证不能盖住调用方正在处理的原异常
        text = type(error).__name__
    return _redact_sensitive_text(text)[:limit]


__all__ = [
    "InterceptHandler",
    "bind_request_id",
    "configure_logging",
    "configure_worker_logging",
    "current_request_id",
    "failure_detail",
    "install_httpx_redaction_filter",
    "logger",
]
