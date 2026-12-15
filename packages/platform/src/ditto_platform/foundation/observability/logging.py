"""日志配置模块。"""

from __future__ import annotations

import re
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson
from loguru import logger as _logger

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
        if key == _SERIALIZED_EXTRA_KEY:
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
        log_entry["exception"] = {
            "type": (
                exc_type.__name__ if exc_type is not None else type(exc.value).__name__
            ),
            "value": str(exc.value),
            "traceback": _format_exception_traceback(exc),
        }

    return log_entry


def _json_formatter(record: dict[str, Any]) -> str:
    """JSON 格式化函数 — 将 loguru record 转为 JSONL."""
    log_entry = _build_log_record(record)
    return orjson.dumps(log_entry, default=str).decode("utf-8") + "\n"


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


def configure_logging(config: ObservabilityConfig) -> None:
    """配置 Loguru 日志系统。"""
    effective = config.get_effective_config()

    _logger.remove()

    if effective.pytest_running:
        return

    log_dir = _resolve_log_dir(config)

    if effective.verbose_logging:
        console_format = (
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
            "<level>{message}</level>"
        )
    else:
        console_format = (
            "{time:YYYY-MM-DD HH:mm:ss} | "
            "{level: <8} | "
            "{name}:{function}:{line} | "
            "{message}"
        )

    if effective.log_to_console:
        if effective.log_format == "json":
            _logger.add(
                sys.stdout,
                format=_json_log_format,
                level=effective.log_level,
                colorize=False,
            )
        else:
            _logger.add(
                sys.stdout,
                format=console_format,
                level=effective.log_level,
                colorize=effective.verbose_logging,
            )

    if effective.log_to_file:
        file_format = (
            _json_log_format
            if effective.log_format == "json" or config.environment.is_production
            else console_format
        )
        log_file = log_dir / (
            "ditto.jsonl" if file_format is _json_log_format else "ditto.log"
        )
        _logger.add(
            log_file,
            format=file_format,
            level=effective.log_level,
            rotation=config.log_rotation_bytes,
            retention=config.log_retention_files,
            compression="gz",
            serialize=False,
        )

        error_log_file = log_dir / "ditto_error.log"
        _logger.add(
            error_log_file,
            level="ERROR",
            format=file_format,
            rotation=config.log_rotation_bytes,
            retention=config.log_retention_files,
            compression="gz",
        )

    if config.environment.is_development:
        _logger.debug("Logging configured for development environment")
    elif config.environment.is_production:
        _logger.info("Logging configured for production environment")
    elif config.environment.is_testing:
        _logger.info("Logging configured for testing environment")


logger = _logger

# 异常原文会进入可导出的留证。只抹掉 URL 可能带出的两样东西：查询串（FRED 把密钥放在
# 查询参数里）和用户信息（带口令的代理地址，口令里的 @ 也算在内），留下路径。
# 孤立的代理项会让 orjson 拒绝整条事件。
_QUERY_STRING = re.compile(r"\?[^\s'\"<>]+")
_URL_USERINFO = re.compile(r"//[^/\s]*@")
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def failure_detail(error: BaseException, *, limit: int = 300) -> str:
    """异常原文：抹掉查询串和用户信息，最多保留 limit 个字符。"""
    try:
        text = str(error)
    except Exception:  # 留证不能盖住调用方正在处理的原异常
        text = type(error).__name__
    detail = _LONE_SURROGATE.sub("\ufffd", text)
    detail = _QUERY_STRING.sub("?<redacted>", detail)
    detail = _URL_USERINFO.sub("//<redacted>@", detail)
    return detail[:limit]


__all__ = ["configure_logging", "failure_detail", "logger"]
