"""Canonical Q11 tiered alert rule catalog (P0 Ops + P1 Decision/Risk)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from ditto_platform.services.notification import NotificationLevel

from ditto_application.processes.alerts.preferences_store import (
    DEFAULT_ALERT_PREFERENCES,
)

type AlertTier = Literal["P0", "P1"]
type AlertDedupMode = Literal["cooldown", "once_per_day"]
type AlertRuleKey = Literal[
    "ops_wave_failure",
    "ops_dq_severe",
    "ops_backup_failure",
    "ops_disk_low_circuit_breaker",
    "ops_intraday_quotes_unavailable",
    "ops_upstream_circuit_open",
    "ops_calendar_hole_detected",
    "ops_historical_tamper_blocked",
    "decision_wave2_signals_ready",
    "decision_strategy_partial_hold",
    "decision_preopen_auction_anomaly",
    "decision_intraday_1r_stop_breach",
    "decision_watchlist_entry_breakout",
    "decision_upcoming_corporate_events_3d",
]


@dataclass(frozen=True, slots=True)
class AlertRuleSpec:
    """Authoritative metadata & default routing policy for one Q11 alert rule."""

    rule_key: AlertRuleKey
    tier: AlertTier
    dedup_mode: AlertDedupMode
    level: NotificationLevel
    label: str
    description: str
    default_enabled: bool
    default_macos_enabled: bool
    default_email_enabled: bool
    default_cooldown_minutes: int


def _spec(
    rule_key: AlertRuleKey,
    *,
    tier: AlertTier,
    dedup_mode: AlertDedupMode,
    level: NotificationLevel,
    label: str,
    description: str,
) -> AlertRuleSpec:
    default = DEFAULT_ALERT_PREFERENCES[rule_key]
    return AlertRuleSpec(
        rule_key=rule_key,
        tier=tier,
        dedup_mode=dedup_mode,
        level=level,
        label=label,
        description=description,
        default_enabled=default.enabled,
        default_macos_enabled=default.macos_enabled,
        default_email_enabled=default.email_enabled,
        default_cooldown_minutes=default.cooldown_minutes,
    )


ALERT_RULE_SPECS: Final[tuple[AlertRuleSpec, ...]] = (
    # P0 Ops (default macOS + email dual-push, cooldown anti-storm)
    _spec(
        "ops_wave_failure",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.ERROR,
        label="每日波次采集失败",
        description=(
            "任一每日定时波次 (Wave 1-4 / 周月任务) 重试耗尽仍失败时触发双通道告警。"
        ),
    ),
    _spec(
        "ops_dq_severe",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.ERROR,
        label="L1 拒写与严重 DQ 隔离",
        description="检测到 L1 拒写或 L2 严重数据质量异常隔离时触发双通道告警。",
    ),
    _spec(
        "ops_backup_failure",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.CRITICAL,
        label="SQLite 热备失败",
        description="定时或手动 SQLite 在线热备校验失败时触发双通道告警。",
    ),
    _spec(
        "ops_disk_low_circuit_breaker",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.CRITICAL,
        label="磁盘剩余空间 2 GiB 熔断",
        description=(
            "目标卷剩余空间低于 2 GiB 或 2x 预估归档体积触发热备熔断时双通道告警。"
        ),
    ),
    _spec(
        "ops_intraday_quotes_unavailable",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.ERROR,
        label="盘中行情双源不可用",
        description=(
            "eltdx 与腾讯兜底都取不到实时报价, 盘中止损/自选突破/盘前竞价检查失明时"
            "双通道告警。"
        ),
    ),
    _spec(
        "ops_upstream_circuit_open",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.ERROR,
        label="上游数据源熔断器开启",
        description=(
            "Tushare 上游在 60 秒滑窗内瞬态失败率 >= 60% 触发三态熔断 OPEN 或 "
            "HALF_OPEN 探测失败重开时触发双通道告警。"
        ),
    ),
    _spec(
        "ops_calendar_hole_detected",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.ERROR,
        label="核心表交易日历内部空洞检出",
        description=(
            "C0/C1 关键行情或估值表检测到历史交易日内部缺口 "
            "(missing_session_count > 0) 时触发双通道告警, "
            "提示执行 ditto data heal-holes。"
        ),
    ),
    _spec(
        "ops_historical_tamper_blocked",
        tier="P0",
        dedup_mode="cooldown",
        level=NotificationLevel.CRITICAL,
        label="已封账历史大批删改熔断拦截",
        description=(
            "写入门检测到对 >3 交易日前已封账网格历史行的大批删改 "
            "(L1_HISTORICAL_TAMPER_SUSPECT) 并已拒写拦截时触发双通道告警。"
        ),
    ),
    # P1 Decision/Risk (default macOS only, optional email, once-per-day dedup)
    _spec(
        "decision_wave2_signals_ready",
        tier="P1",
        dedup_mode="once_per_day",
        level=NotificationLevel.INFO,
        label="20:20 Wave 2 信号就绪摘要",
        description="Wave 2 收盘流水完结并生成次日待执行信号后发送买/卖/排雷笔数摘要。",
    ),
    _spec(
        "decision_strategy_partial_hold",
        tier="P1",
        dedup_mode="once_per_day",
        level=NotificationLevel.WARNING,
        label="单策略部分出单/部分挂起待补发",
        description=(
            "晚间 Wave 2 仅部分活跃策略就绪出单、其余策略因专属 C1/C2 依赖缺数挂起 "
            "(held_pending_recovery) 等待 Wave 3 补发时推送明晰清单。"
        ),
    ),
    _spec(
        "decision_preopen_auction_anomaly",
        tier="P1",
        dedup_mode="once_per_day",
        level=NotificationLevel.WARNING,
        label="09:24 盘前竞价异常拦截",
        description=(
            "仅当今日待执行信号出现一字板、临时停牌或 |Gap_ATR| > 1.5 时触发警示。"
        ),
    ),
    _spec(
        "decision_intraday_1r_stop_breach",
        tier="P1",
        dedup_mode="once_per_day",
        level=NotificationLevel.WARNING,
        label="盘中持仓跌破 1R 止损线",
        description=(
            "交易时段实盘持仓现价跌破预设 1R 止损位时触发提醒 (每标的每日最多 1 次)。"
        ),
    ),
    _spec(
        "decision_watchlist_entry_breakout",
        tier="P1",
        dedup_mode="once_per_day",
        level=NotificationLevel.INFO,
        label="自选股突破计划入场线",
        description=(
            "交易时段自选标的现价触及或突破预设入场线时触发提醒 (每标的每日最多 1 次)。"
        ),
    ),
    _spec(
        "decision_upcoming_corporate_events_3d",
        tier="P1",
        dedup_mode="once_per_day",
        level=NotificationLevel.INFO,
        label="持仓未来 3 交易日重要事件",
        description="持仓标的未来 3 个交易日临近解禁、分红除权或业绩窗时发送前瞻提醒。",
    ),
)

ALERT_RULE_CATALOG: Final[dict[str, AlertRuleSpec]] = {
    spec.rule_key: spec for spec in ALERT_RULE_SPECS
}

__all__ = [
    "ALERT_RULE_CATALOG",
    "ALERT_RULE_SPECS",
    "AlertDedupMode",
    "AlertRuleKey",
    "AlertRuleSpec",
    "AlertTier",
]
