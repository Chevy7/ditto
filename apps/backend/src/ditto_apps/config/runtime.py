"""Explicit runtime path configuration and readiness checks."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from ditto_platform.foundation import Environment

from ditto_apps.errors import AppsError

__all__ = [
    "DEFAULT_WORKSTATION_PORT",
    "MAX_WORKSTATION_PORT",
    "MIN_WORKSTATION_PORT",
    "ReadinessCheck",
    "RuntimeConfigurationError",
    "RuntimePaths",
    "configured_cache_root",
    "configured_config_root",
    "configured_data_root",
    "configured_state_root",
    "evaluate_runtime_readiness",
    "load_runtime_paths",
    "margin_first_fetch_effective_on",
    "override_data_root",
    "override_state_root",
    "resolve_cors_origins",
    "resolve_runtime_paths",
    "resolve_web_dist_dir",
    "resolve_workstation_port",
    "state_root_matches",
]

DEFAULT_WORKSTATION_PORT: Final = 8100
MIN_WORKSTATION_PORT: Final = 1
MAX_WORKSTATION_PORT: Final = 65535

_STATE_ROOT_OVERRIDE: ContextVar[Path | None] = ContextVar(
    "ditto_state_root_override",
    default=None,
)
_DATA_ROOT_OVERRIDE: ContextVar[Path | None] = ContextVar(
    "ditto_data_root_override",
    default=None,
)

_DEFAULT_CORS_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
)


class RuntimeConfigurationError(AppsError):
    """Raised when the deployment runtime path contract is incomplete."""


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    """Filesystem roots supplied by the deployment composition root."""

    config_root: Path
    state_root: Path
    cache_root: Path
    data_root: Path = field(default_factory=Path)

    def __post_init__(self) -> None:
        """Default ``data_root`` to ``state_root`` when not explicitly provided."""
        if not self.data_root.parts:
            object.__setattr__(self, "data_root", self.state_root)

    @property
    def intraday_cache_root(self) -> Path:
        """Isolated physical root for Tier-2.5 intraday Parquet caches."""
        return self.cache_root / "intraday"


@dataclass(frozen=True, slots=True)
class ReadinessCheck:
    """Result of one operational readiness check."""

    ok: bool
    detail: str


def margin_first_fetch_effective_on() -> date | None:
    """The session on which the operator installs the 09:50 schedule."""
    raw = os.getenv("DITTO_MARGIN_FIRST_FETCH_EFFECTIVE_ON")
    if raw is None:
        return None
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        day = None
    if day is None or raw != day.isoformat():
        raise RuntimeConfigurationError(
            "DITTO_MARGIN_FIRST_FETCH_EFFECTIVE_ON must be YYYY-MM-DD"
        )
    return day


def resolve_runtime_paths(
    environment: Environment,
    *,
    environ: Mapping[str, str] | None = None,
    fallback: RuntimePaths | None = None,
) -> RuntimePaths:
    """Resolve roots without inspecting a checkout or the process working directory."""
    state_root = configured_state_root(environ)
    values = os.environ if environ is None else environ
    config_root = _configured_path(values, "DITTO_CONFIG_ROOT")
    cache_root = _configured_path(values, "DITTO_CACHE_ROOT")
    explicit_data_root = configured_data_root(environ)

    if fallback is not None and environment is not Environment.PRODUCTION:
        config_root = config_root or fallback.config_root
        state_root = state_root or fallback.state_root
        cache_root = cache_root or fallback.cache_root
        if explicit_data_root is None and fallback.data_root != fallback.state_root:
            explicit_data_root = fallback.data_root

    missing: list[str] = []
    if config_root is None:
        missing.append("DITTO_CONFIG_ROOT")
    if state_root is None:
        missing.append("DITTO_STATE_ROOT")
    if cache_root is None:
        missing.append("DITTO_CACHE_ROOT")
    if config_root is None or state_root is None or cache_root is None:
        names = ", ".join(missing)
        raise RuntimeConfigurationError(f"Missing required runtime path(s): {names}")

    data_root = explicit_data_root if explicit_data_root is not None else state_root
    for name, path in (
        ("DITTO_CONFIG_ROOT", config_root),
        ("DITTO_STATE_ROOT", state_root),
        ("DITTO_CACHE_ROOT", cache_root),
        ("DITTO_DATA_ROOT", data_root),
    ):
        if not path.is_absolute():
            raise RuntimeConfigurationError(f"{name} must be an absolute path")
    return RuntimePaths(
        config_root=config_root,
        state_root=state_root,
        cache_root=cache_root,
        data_root=data_root,
    )


def configured_cache_root() -> Path | None:
    """Read the explicit runtime cache directory."""
    return _configured_path(os.environ, "DITTO_CACHE_ROOT")


def configured_config_root(
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Return the config root as runtime composition reads it, or None."""
    values = os.environ if environ is None else environ
    return _configured_path(values, "DITTO_CONFIG_ROOT")


@contextmanager
def override_state_root(state_root: Path | str) -> Generator[Path]:
    """Scope a thread/task-local state root override without mutating ``os.environ``."""
    resolved = Path(state_root).expanduser().resolve(strict=False)
    token = _STATE_ROOT_OVERRIDE.set(resolved)
    try:
        yield resolved
    finally:
        _STATE_ROOT_OVERRIDE.reset(token)


@contextmanager
def override_data_root(data_root: Path | str) -> Generator[Path]:
    """Scope a thread/task-local Parquet data root override without mutating env."""
    resolved = Path(data_root).expanduser().resolve(strict=False)
    token = _DATA_ROOT_OVERRIDE.set(resolved)
    try:
        yield resolved
    finally:
        _DATA_ROOT_OVERRIDE.reset(token)


def configured_data_root(
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Return explicit Parquet data root (``DITTO_DATA_ROOT`` / ``DATA_ROOT``)."""
    if environ is None and (override := _DATA_ROOT_OVERRIDE.get()) is not None:
        return override
    values = os.environ if environ is None else environ
    for name in ("DITTO_DATA_ROOT", "DATA_ROOT"):
        if configured := _configured_path(values, name):
            return configured
    return None


def configured_state_root(
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Return the state root, with transition aliases isolated here."""
    if environ is None and (override := _STATE_ROOT_OVERRIDE.get()) is not None:
        return override
    values = os.environ if environ is None else environ
    for name in ("DITTO_STATE_ROOT", "DITTO_DATA_ROOT", "DATA_ROOT"):
        if configured := _configured_path(values, name):
            return configured
    return None


def resolve_web_dist_dir(
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve and validate the optional static Web build directory."""
    values = os.environ if environ is None else environ
    configured = _configured_path(values, "DITTO_WEB_DIST_DIR")
    if configured is None:
        return None
    if not configured.is_absolute():
        raise RuntimeConfigurationError("DITTO_WEB_DIST_DIR must be an absolute path")
    if not configured.is_dir():
        raise RuntimeConfigurationError(
            f"DITTO_WEB_DIST_DIR is not an existing directory: {configured}"
        )
    resolved = configured.resolve(strict=True)
    index_html = resolved / "index.html"
    if not index_html.is_file():
        raise RuntimeConfigurationError(
            f"DITTO_WEB_DIST_DIR must contain index.html: {resolved}"
        )
    return resolved


def resolve_workstation_port(
    environ: Mapping[str, str] | None = None,
) -> int:
    """Resolve local workstation listen port from ``DITTO_PORT`` or default ``8100``."""
    values = os.environ if environ is None else environ
    raw = values.get("DITTO_PORT")
    if raw is None or not raw.strip():
        return DEFAULT_WORKSTATION_PORT
    try:
        port = int(raw.strip())
    except ValueError as exc:
        raise RuntimeConfigurationError(
            f"Invalid DITTO_PORT: {raw!r} "
            f"(DITTO_PORT must be between {MIN_WORKSTATION_PORT} and "
            f"{MAX_WORKSTATION_PORT})"
        ) from exc
    if not MIN_WORKSTATION_PORT <= port <= MAX_WORKSTATION_PORT:
        raise RuntimeConfigurationError(
            f"DITTO_PORT must be between {MIN_WORKSTATION_PORT} and "
            f"{MAX_WORKSTATION_PORT} (got {port})"
        )
    return port


def state_root_matches(expected: Path) -> bool:
    """Return whether runtime composition is bound to an exact state root."""
    configured = configured_state_root()
    return configured is not None and configured.resolve(
        strict=False
    ) == expected.expanduser().resolve(strict=False)


def resolve_cors_origins(
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Resolve an exact CORS allowlist with one legacy environment alias."""
    values = os.environ if environ is None else environ
    if "DITTO_CORS_ORIGINS" in values:
        raw = values["DITTO_CORS_ORIGINS"]
    elif "CORS_ORIGINS" in values:
        raw = values["CORS_ORIGINS"]
    else:
        return _DEFAULT_CORS_ORIGINS

    origins: list[str] = []
    seen: set[str] = set()
    for candidate in raw.split(","):
        origin = candidate.strip()
        if not origin:
            continue
        _validate_origin(origin)
        if origin not in seen:
            seen.add(origin)
            origins.append(origin)
    return tuple(origins)


def load_runtime_paths(environment: Environment) -> RuntimePaths:
    """Load paths from deployment input or non-checkout environment defaults."""
    if environment is Environment.PRODUCTION:
        return resolve_runtime_paths(environment)

    if environment is Environment.TESTING:
        isolated_root = Path(tempfile.mkdtemp(prefix="ditto-backend-test-"))
        fallback = RuntimePaths(
            config_root=isolated_root,
            state_root=isolated_root / "state",
            cache_root=isolated_root / "cache",
        )
    else:
        values = os.environ
        fallback = RuntimePaths(
            config_root=_xdg_root(
                values,
                variable="XDG_CONFIG_HOME",
                default=Path.home() / ".config",
            ),
            state_root=_xdg_root(
                values,
                variable="XDG_STATE_HOME",
                default=Path.home() / ".local" / "state",
            ),
            cache_root=_xdg_root(
                values,
                variable="XDG_CACHE_HOME",
                default=Path.home() / ".cache",
            ),
        )
    return resolve_runtime_paths(environment, fallback=fallback)


def _xdg_root(
    values: Mapping[str, str],
    *,
    variable: str,
    default: Path,
) -> Path:
    """Resolve one development-only user root without consulting a checkout."""
    configured = _configured_path(values, variable)
    root = configured or default
    if not root.is_absolute():
        raise RuntimeConfigurationError(f"{variable} must be an absolute path")
    return root / "ditto"


def evaluate_runtime_readiness(
    paths: RuntimePaths | None,
    *,
    initialized: bool,
) -> dict[str, ReadinessCheck]:
    """Evaluate startup state and actual filesystem availability."""
    checks = {
        "startup": ReadinessCheck(
            ok=initialized,
            detail="initialized" if initialized else "initialization incomplete",
        )
    }
    if paths is None:
        unavailable = ReadinessCheck(ok=False, detail="runtime path not configured")
        checks.update(
            config_root=unavailable,
            state_root=unavailable,
            cache_root=unavailable,
        )
        return checks

    checks["config_root"] = _check_directory(paths.config_root, writable=False)
    checks["state_root"] = _check_directory(paths.state_root, writable=True)
    checks["cache_root"] = _check_directory(paths.cache_root, writable=True)
    if paths.data_root != paths.state_root:
        checks["data_root"] = _check_directory(paths.data_root, writable=True)
    return checks


def _configured_path(values: Mapping[str, str], name: str) -> Path | None:
    raw = values.get(name, "").strip()
    return Path(raw).expanduser() if raw else None


def _validate_origin(origin: str) -> None:
    if "*" in origin:
        raise RuntimeConfigurationError("CORS origin must not contain wildcards")
    try:
        parsed = urlsplit(origin)
        _ = parsed.port
    except ValueError as error:
        raise RuntimeConfigurationError(f"Invalid CORS origin: {origin!r}") from error
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.netloc.endswith(":")
    ):
        raise RuntimeConfigurationError(f"Invalid CORS origin: {origin!r}")


def _check_directory(path: Path, *, writable: bool) -> ReadinessCheck:
    if not path.is_dir():
        return ReadinessCheck(ok=False, detail="directory unavailable")
    try:
        if writable:
            with tempfile.NamedTemporaryFile(
                dir=path,
                prefix=".ditto-readiness-",
            ):
                pass
        else:
            with os.scandir(path):
                pass
    except OSError as error:
        return ReadinessCheck(
            ok=False,
            detail=f"filesystem error: {type(error).__name__}",
        )
    return ReadinessCheck(ok=True, detail="available")
