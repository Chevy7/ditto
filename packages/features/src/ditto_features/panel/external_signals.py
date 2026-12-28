"""PIT-validated External Alpha Signal protocol (zero ML runtime dependencies)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Final, Literal

import polars as pl
from ditto_kernel.query_clock import PRE_OPEN, QueryClock

from ditto_features.custom_factors import (
    ExternalAlphaSignalInput,
    ExternalAlphaSignalRow,
    ExternalAlphaSignalStorePort,
)
from ditto_features.errors import FactorValidationError

__all__ = [
    "EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV",
    "EXTERNAL_SIGNAL_REQUIRED_COLUMNS",
    "ExternalSignalRegistryService",
    "normalize_external_signal_frame",
    "resolve_external_signal_allowed_dirs",
    "validate_external_signal_name",
]

EXTERNAL_SIGNAL_ALLOWED_DIRS_ENV: Final[str] = "DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS"
EXTERNAL_SIGNAL_REQUIRED_COLUMNS: tuple[str, ...] = (
    "trade_date",
    "instrument_id",
    "alpha_score",
)
_SIGNAL_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")


def validate_external_signal_name(signal_name: str) -> str:
    """Validate that signal_name is a safe DSL column identifier for ``ext.<name>``."""
    cleaned = signal_name.strip()
    if not _SIGNAL_NAME_RE.match(cleaned):
        raise FactorValidationError(
            "signal_name must match ^[a-zA-Z][a-zA-Z0-9_]{0,63}$ for ext.<name> DSL",
            error_code="EXTERNAL_SIGNAL_INVALID_NAME",
        )
    return cleaned


def _coerce_date_expr(col_name: str) -> pl.Expr:
    return (
        pl.col(col_name)
        .cast(pl.String, strict=False)
        .str.slice(0, 10)
        .str.to_date("%Y-%m-%d", strict=False)
    )


def _read_signal_file(path: Path) -> tuple[pl.DataFrame, Literal["parquet", "csv"]]:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return pl.read_parquet(path), "parquet"
    if suffix == ".csv":
        return pl.read_csv(path), "csv"
    raise FactorValidationError(
        f"unsupported external signal extension '{suffix}'; expected .parquet or .csv",
        error_code="EXTERNAL_SIGNAL_UNSUPPORTED_FORMAT",
    )


def normalize_external_signal_frame(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Validate and normalize an external alpha signal frame to canonical types.

    Required columns: ``trade_date``, ``instrument_id``, ``alpha_score``.
    Optional knowledge cutoff column: ``available_at`` (Date or ISO timestamp).
    """
    missing = [c for c in EXTERNAL_SIGNAL_REQUIRED_COLUMNS if c not in frame.columns]
    if missing:
        raise FactorValidationError(
            f"external signal table missing required columns: {', '.join(missing)}",
            error_code="EXTERNAL_SIGNAL_SCHEMA_INVALID",
        )
    has_available_at = "available_at" in frame.columns
    exprs: list[pl.Expr] = [
        (
            pl.col("trade_date").cast(pl.Date, strict=False)
            if frame.schema["trade_date"] == pl.Date
            else _coerce_date_expr("trade_date")
        ).alias("trade_date"),
        pl.col("instrument_id").cast(pl.Int64, strict=False).alias("instrument_id"),
        pl.col("alpha_score").cast(pl.Float64, strict=False).alias("alpha_score"),
    ]
    if has_available_at:
        av_dtype = frame.schema["available_at"]
        exprs.append(
            (
                pl.col("available_at").cast(pl.Date, strict=False)
                if av_dtype == pl.Date
                else _coerce_date_expr("available_at")
            ).alias("available_at")
        )

    out = frame.select(exprs).filter(
        pl.col("trade_date").is_not_null() & pl.col("instrument_id").is_not_null()
    )
    out = out.with_columns(
        pl.when(pl.col("alpha_score").is_finite())
        .then(pl.col("alpha_score"))
        .otherwise(None)
        .alias("alpha_score")
    )
    if out.is_empty():
        raise FactorValidationError(
            "external signal table contains zero valid (trade_date, instrument_id)",
            error_code="EXTERNAL_SIGNAL_EMPTY",
        )
    finite_count = int(out["alpha_score"].is_not_null().sum())
    if finite_count == 0:
        raise FactorValidationError(
            "external signal table contains zero finite alpha_score values",
            error_code="EXTERNAL_SIGNAL_NO_FINITE_SCORES",
        )
    return out


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_external_signal_allowed_dirs(
    *,
    state_root: Path | str | None = None,
    allowed_dirs: Sequence[Path | str] | None = None,
    extra_dirs_env_value: str | None = None,
    path_sep: str = ":",
) -> tuple[Path, ...]:
    """Resolve canonical allowed root directories for external alpha signal files."""
    roots: list[Path] = []
    if state_root is not None:
        roots.append(
            (Path(state_root).expanduser() / "external_signals").resolve(strict=False)
        )
    if allowed_dirs is not None:
        for entry in allowed_dirs:
            roots.append(Path(entry).expanduser().resolve(strict=False))
    raw_env = (extra_dirs_env_value or "").strip()
    if raw_env:
        for token in raw_env.split(path_sep):
            cleaned = token.strip()
            if cleaned:
                roots.append(Path(cleaned).expanduser().resolve(strict=False))
    return tuple(dict.fromkeys(roots))


class ExternalSignalRegistryService:
    """Register and PIT-load external ML/custom alpha signal tables."""

    def __init__(
        self,
        store: ExternalAlphaSignalStorePort,
        *,
        state_root: Path | str | None = None,
        allowed_dirs: Sequence[Path | str] | None = None,
    ) -> None:
        self._store: ExternalAlphaSignalStorePort = store
        self._state_root = state_root
        self._explicit_allowed_dirs = (
            tuple(allowed_dirs) if allowed_dirs is not None else None
        )

    def _allowed_dirs(self) -> tuple[Path, ...]:
        return resolve_external_signal_allowed_dirs(
            state_root=self._state_root,
            allowed_dirs=self._explicit_allowed_dirs,
        )

    def _validate_allowed_path(
        self,
        raw_path: str | Path,
        *,
        require_exists: bool,
    ) -> Path:
        expanded = Path(raw_path).expanduser()
        if require_exists:
            try:
                resolved = expanded.resolve(strict=True)
            except OSError as exc:
                raise FactorValidationError(
                    f"external signal file not found: {expanded}",
                    error_code="EXTERNAL_SIGNAL_FILE_NOT_FOUND",
                ) from exc
            if not resolved.is_file():
                raise FactorValidationError(
                    f"external signal file not found: {resolved}",
                    error_code="EXTERNAL_SIGNAL_FILE_NOT_FOUND",
                )
        else:
            resolved = expanded.resolve(strict=False)

        allowed = self._allowed_dirs()
        if not allowed or not any(resolved.is_relative_to(root) for root in allowed):
            allowed_desc = (
                ", ".join(str(r) for r in allowed) if allowed else "none configured"
            )
            raise FactorValidationError(
                f"external signal path {resolved} escapes allowed directories "
                f"({allowed_desc})",
                error_code="EXTERNAL_SIGNAL_PATH_NOT_ALLOWED",
            )
        return resolved

    def register_file(
        self,
        *,
        signal_name: str,
        file_path: str | Path,
        asset_class: Literal["stock", "etf"] = "stock",
        description: str = "",
    ) -> ExternalAlphaSignalRow:
        """Validate a Parquet/CSV signal file and register it in workstation.sqlite."""
        clean_name = validate_external_signal_name(signal_name)
        resolved = self._validate_allowed_path(file_path, require_exists=True)
        raw, fmt = _read_signal_file(resolved)
        norm = normalize_external_signal_frame(raw)
        has_available_at = "available_at" in norm.columns
        if has_available_at and int(norm["available_at"].is_null().sum()) > 0:
            raise FactorValidationError(
                "external signal available_at has null/invalid dates (PIT fail-closed)",
                error_code="EXTERNAL_SIGNAL_INVALID_AVAILABLE_AT",
            )
        min_td_raw = norm["trade_date"].min()
        max_td_raw = norm["trade_date"].max()
        min_td = min_td_raw if isinstance(min_td_raw, date) else None
        max_td = max_td_raw if isinstance(max_td_raw, date) else None
        return self._store.upsert_external_signal(
            ExternalAlphaSignalInput(
                signal_name=clean_name,
                storage_path=str(resolved),
                file_format=fmt,
                asset_class=asset_class,
                description=description,
                row_count=norm.height,
                instrument_count=int(norm["instrument_id"].n_unique()),
                min_trade_date=min_td,
                max_trade_date=max_td,
                has_available_at=has_available_at,
                checksum_sha256=_file_sha256(resolved),
            )
        )

    def register_frame(
        self,
        *,
        signal_name: str,
        frame: pl.DataFrame,
        output_path: str | Path,
        asset_class: Literal["stock", "etf"] = "stock",
        description: str = "",
    ) -> ExternalAlphaSignalRow:
        """Validate, atomically write a signal frame to Parquet, and register it."""
        clean_name = validate_external_signal_name(signal_name)
        norm = normalize_external_signal_frame(frame)
        target = self._validate_allowed_path(output_path, require_exists=False)
        if target.suffix.lower() != ".parquet":
            target = target.with_suffix(".parquet")
        target = self._validate_allowed_path(target, require_exists=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        norm.write_parquet(tmp)
        tmp.replace(target)
        return self.register_file(
            signal_name=clean_name,
            file_path=target,
            asset_class=asset_class,
            description=description,
        )

    def _registered_file(self, clean_name: str) -> Path:
        meta = self._store.get_external_signal(clean_name)
        if meta is None:
            raise FactorValidationError(
                f"external alpha signal 'ext.{clean_name}' is not registered",
                error_code="EXTERNAL_SIGNAL_NOT_FOUND",
            )
        return self._validate_allowed_path(meta.storage_path, require_exists=True)

    def file_revision(self, signal_name: str) -> tuple[int, ...]:
        """Bind queued work to this local file without reading signal values."""
        stat = self._registered_file(validate_external_signal_name(signal_name)).stat()
        return (
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )

    def load_pit_signal(
        self,
        signal_name: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pl.DataFrame:
        """
        Load a registered external signal with strict PIT fail-closed truncation.

        Enforces:
        1. ``trade_date <= clock.as_of_date``
        2. When ``available_at`` exists: ``available_at <= clock.as_of_date`` AND
           ``available_at <= trade_date`` (prevents retroactive look-ahead leaks).
        3. Deterministic deduplication per ``(instrument_id, trade_date)``.
        """
        clean_name = validate_external_signal_name(signal_name)
        path = self._registered_file(clean_name)
        raw, _ = _read_signal_file(path)
        norm = normalize_external_signal_frame(raw)

        effective_end = (
            min(end_date, clock.as_of_date)
            if end_date is not None
            else clock.as_of_date
        )
        # Strict PIT phase ordering: PRE_OPEN(D) < POST_CLOSE(D).
        # Signals for trade_date == D are generated from D's close and therefore
        # are not yet visible at PRE_OPEN(D).
        if clock.phase == PRE_OPEN:
            cond = (pl.col("trade_date") < pl.lit(clock.as_of_date)) & (
                pl.col("trade_date") <= pl.lit(effective_end)
            )
            avail_cond = pl.col("available_at") < pl.lit(clock.as_of_date)
        else:
            cond = pl.col("trade_date") <= pl.lit(effective_end)
            avail_cond = pl.col("available_at") <= pl.lit(clock.as_of_date)
        if start_date is not None:
            cond = cond & (pl.col("trade_date") >= pl.lit(start_date))
        if "available_at" in norm.columns:
            cond = (
                cond
                & pl.col("available_at").is_not_null()
                & avail_cond
                & (pl.col("available_at") <= pl.col("trade_date"))
            )
        filtered = norm.filter(cond)
        if "available_at" in filtered.columns:
            filtered = filtered.sort(["instrument_id", "trade_date", "available_at"])
        else:
            filtered = filtered.sort(["instrument_id", "trade_date"])
        deduped = filtered.unique(
            subset=["instrument_id", "trade_date"],
            keep="last",
            maintain_order=True,
        )
        return deduped.select(
            "instrument_id",
            "trade_date",
            pl.col("alpha_score").alias(f"ext.{clean_name}"),
        )

    def list_signals(self) -> list[ExternalAlphaSignalRow]:
        """List all registered external alpha signals."""
        return self._store.list_external_signals()

    def delete_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal by name."""
        return self._store.delete_external_signal(signal_name)
