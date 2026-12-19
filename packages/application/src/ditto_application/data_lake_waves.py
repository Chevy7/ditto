"""Authoritative 4-wave (+ weekly/monthly) Data Layer v2 schedule definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "WAVE1_CORE_DATASETS",
    "WAVE_DEFINITIONS",
    "WEEKLY_SCHEDULE_HOUR_SHANGHAI",
    "WaveName",
    "WaveSpec",
    "wave1_failure_blocks_wave2",
]

type WaveName = Literal["wave4", "wave1", "wave2", "wave3", "weekly", "monthly"]

WEEKLY_SCHEDULE_HOUR_SHANGHAI: Final[int] = 7
WAVE1_CORE_DATASETS: Final[frozenset[str]] = frozenset(
    {"equity_daily", "equity_daily_basic"}
)


def wave1_failure_blocks_wave2(failed_datasets: object) -> bool:
    """
    Return whether a failed ``wave1`` blocks downstream ``wave2`` catch-up.

    Per ``local-214`` D2.5: non-core single-table failures in ``wave1`` (e.g.
    ``index_futures_basis`` or ``macro_cn_macro``) do NOT block ``wave2`` after
    sleep wakeup; core price/valuation failures (``equity_daily`` /
    ``equity_daily_basic``) or unknown/crashed runs still defer ``wave2``.
    """
    if not isinstance(failed_datasets, (list, tuple, set, frozenset)):
        return True
    normalized = {str(ds) for ds in failed_datasets if ds}
    if not normalized:
        return True
    return bool(normalized & WAVE1_CORE_DATASETS)


@dataclass(frozen=True, slots=True)
class WaveSpec:
    """Declarative schedule and dataset ownership for one Data Layer v2 wave."""

    wave: WaveName
    label: str
    schedule_time_shanghai: str
    cron: str
    datasets: tuple[str, ...]
    triggers_eod_signal: bool = False
    can_recover_eod_signal: bool = False
    runs_sqlite_backup: bool = False
    retries_failed_daily: bool = False


WAVE_DEFINITIONS: Final[dict[WaveName, WaveSpec]] = {
    "wave4": WaveSpec(
        wave="wave4",
        label="盘前海外与两融份额波",
        schedule_time_shanghai="08:45",
        cron="45 8 * * 1-5",
        datasets=(
            "smart_pledge_margin",
            "etf_daily",
            "index_daily",
            "macro_us_fred",
            "macro_fx_commodity",
        ),
        retries_failed_daily=True,
    ),
    "wave1": WaveSpec(
        wave="wave1",
        label="盘后核心行情与利率基差波",
        schedule_time_shanghai="17:30",
        cron="30 17 * * 1-5",
        datasets=(
            "equity_daily",
            "equity_daily_basic",
            "etf_daily",
            "index_daily",
            "index_valuation",
            "macro_cn_macro",
            "index_futures_basis",
        ),
    ),
    "wave2": WaveSpec(
        wave="wave2",
        label="晚间决策全量波 (20:20 触发信号/Paper)",
        schedule_time_shanghai="20:15",
        cron="15 20 * * 1-5",
        datasets=(
            "equity_moneyflow",
            "equity_cyq_perf",
            "smart_limit_list",
            "smart_top_list_inst",
            "smart_industry_flow",
            "equity_financial_raw",
            "equity_financial_ttm",
            "equity_earnings_events",
            "smart_share_float",
            "smart_repurchase",
            "smart_holder_trade",
            "etf_dividend",
            "ref_dividend",
        ),
        triggers_eod_signal=True,
        retries_failed_daily=True,
    ),
    "wave3": WaveSpec(
        wave="wave3",
        label="夜间稽核、补拉与 SQLite 热备波",
        schedule_time_shanghai="22:15",
        cron="15 22 * * 1-5",
        datasets=("etf_daily", "macro_cn_macro"),
        can_recover_eod_signal=True,
        runs_sqlite_backup=True,
        retries_failed_daily=True,
    ),
    "weekly": WaveSpec(
        wave="weekly",
        label="周末参考表、海外宏观与股东户数波",
        schedule_time_shanghai=f"Sat {WEEKLY_SCHEDULE_HOUR_SHANGHAI:02d}:00",
        cron=f"0 {WEEKLY_SCHEDULE_HOUR_SHANGHAI} * * 6",
        datasets=(
            "smart_holder_number",
            "smart_pledge_margin",
            "macro_cn_macro",
            "macro_us_fred",
            "macro_fx_commodity",
            "index_daily",
        ),
    ),
    "monthly": WaveSpec(
        wave="monthly",
        label="月初历史财报重述与指数权重波",
        schedule_time_shanghai="First Sat 04:00",
        cron="0 4 1-7 * 6",
        datasets=(
            "index_weights",
            "ref_industry_member",
            "equity_financial_raw",
            "equity_financial_ttm",
        ),
    ),
}
