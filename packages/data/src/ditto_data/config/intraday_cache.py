"""Tier-2.5 intraday disk cache and Tier-3 ephemeral live store configuration."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["IntradayCacheSettings"]

_DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024  # 512 MiB


class IntradayCacheSettings(BaseModel):
    """Configuration for physically isolated ``cache_root/intraday`` and live TTLs."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    cache_dir: Path
    max_total_bytes: int = Field(default=_DEFAULT_MAX_TOTAL_BYTES, ge=1024)
    bars_ttl_days: int = Field(default=180, ge=1)
    ticks_ttl_days: int = Field(default=365, ge=1)
    max_batch_symbols: int = Field(default=50, ge=1, le=80)
    batch_quote_ttl_seconds: float = Field(default=3.0, ge=0.0)
    live_quote_ttl_seconds: float = Field(default=5.0, ge=0.0)
    auction_ttl_seconds: float = Field(default=3.0, ge=0.0)
    live_pulse_ttl_seconds: float = Field(default=10.0, ge=0.0)
    volume_comparison_ttl_seconds: float = Field(default=15.0, ge=0.0)
    status_list_ttl_seconds: float = Field(default=300.0, ge=0.0)
    mtime_touch_interval_seconds: float = Field(default=3600.0, ge=0.0)
    prune_every_n_writes: int = Field(default=8, ge=1)

    @property
    def bars_dir(self) -> Path:
        """Directory holding per-symbol closed unadjusted 5m Parquet files."""
        return self.cache_dir / "bars_5m"

    @property
    def ticks_dir(self) -> Path:
        """Directory holding immutable per-symbol per-day tick Parquet files."""
        return self.cache_dir / "ticks"

    @property
    def locks_dir(self) -> Path:
        """Directory holding per-symbol and non-blocking prune lock files."""
        return self.cache_dir / "locks"
