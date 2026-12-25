"""Authoritative 4-wave (+ weekly/monthly) Lake v2 schedule definitions (39 tables)."""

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
    {"eq_bar_daily", "eq_valuation_daily", "rate_cn_yield_daily"}
)


def wave1_failure_blocks_wave2(failed_datasets: object) -> bool:
    """
    Return whether a failed ``wave1`` blocks downstream ``wave2`` catch-up.

    Non-core single-table failures in ``wave1`` (e.g. ``fut_index_basis_daily``)
    do NOT block ``wave2`` after sleep wakeup; core price/valuation/rate failures
    (``eq_bar_daily`` / ``eq_valuation_daily`` / ``rate_cn_yield_daily``) or
    unknown/crashed runs still defer ``wave2``.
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
            "eq_margin_daily",
            "ref_margin_eligibility_intervals",
            "etf_nav_daily",
            "idx_global_bar_daily",
            "rate_us_yield_daily",
            "macro_us_indicator_vintages",
            "fx_bar_daily",
            "commodity_spot_bar_daily",
            "fut_global_bar_daily",
            "crypto_bar_daily",
        ),
        retries_failed_daily=True,
    ),
    "wave1": WaveSpec(
        wave="wave1",
        label="盘后核心行情与利率基差波",
        schedule_time_shanghai="17:30",
        cron="30 17 * * 1-5",
        datasets=(
            "corp_dividend_events",
            "etf_dividend_events",
            "ref_security_status_intervals",
            "eq_bar_daily",
            "eq_valuation_daily",
            "etf_bar_daily",
            "idx_bar_daily",
            "idx_valuation_daily",
            "rate_cn_yield_daily",
            "rate_exchange_repo_daily",
            "cb_bar_daily",
            "fut_cn_bar_daily",
            "fut_index_basis_daily",
        ),
    ),
    "wave2": WaveSpec(
        wave="wave2",
        label="晚间决策全量波 (20:20 触发信号/Paper)",
        schedule_time_shanghai="20:15",
        cron="15 20 * * 1-5",
        datasets=(
            "eq_moneyflow_daily",
            "eq_chip_distribution_daily",
            "eq_limit_hit_daily",
            "eq_dragon_tiger_seat_daily",
            "idx_sector_moneyflow_daily",
            "fin_statement_vintages",
            "fin_metric_vintages",
            "fin_earnings_events",
            "corp_share_unlock_events",
            "corp_repurchase_events",
            "corp_insider_trade_events",
        ),
        triggers_eod_signal=True,
        retries_failed_daily=True,
    ),
    "wave3": WaveSpec(
        wave="wave3",
        label="夜间稽核、补拉与 SQLite 热备波",
        schedule_time_shanghai="22:15",
        cron="15 22 * * 1-5",
        datasets=("etf_nav_daily", "macro_cn_indicator_vintages"),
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
            "corp_holder_count_events",
            "corp_equity_pledge_weekly",
            "macro_cn_indicator_vintages",
            "macro_us_indicator_vintages",
            "rate_us_yield_daily",
            "fx_bar_daily",
            "commodity_spot_bar_daily",
            "idx_global_bar_daily",
            "fut_global_bar_daily",
            "crypto_bar_daily",
        ),
    ),
    "monthly": WaveSpec(
        wave="monthly",
        label="月初历史财报重述与指数权重波",
        schedule_time_shanghai="First Sat 04:00",
        cron="0 4 1-7 * 6",
        datasets=(
            "idx_constituent_weight_monthly",
            "ref_industry_intervals",
            "fin_statement_vintages",
            "fin_metric_vintages",
        ),
    ),
}
