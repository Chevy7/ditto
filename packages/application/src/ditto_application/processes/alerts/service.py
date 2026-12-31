"""Tiered macOS + email alert routing, preference management, and deduplication."""

from __future__ import annotations

import sqlite3
import sys
import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final, Literal, Protocol
from zoneinfo import ZoneInfo

from ditto_data.catalog.lake_catalog_store import (
    AlertDispatchLogInput,
    LakeCatalogStore,
)
from ditto_platform.services.notification import (
    AlertManager,
    ChannelDeliveryResult,
    MacOSNotificationSender,
    NotificationLevel,
)

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.alerts.catalog import (
    ALERT_RULE_CATALOG,
    ALERT_RULE_SPECS,
    AlertRuleSpec,
    AlertTier,
)
from ditto_application.processes.alerts.preferences_store import (
    AlertPreferenceInput,
    AlertPreferencesStorePort,
    alert_preferences_for_root,
)

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_PRIMARY_CHANNELS: Final[frozenset[str]] = frozenset({"macos", "email"})
_PREOPEN_GAP_ATR_THRESHOLD: Final[float] = 1.5
_MAX_COOLDOWN_MINUTES: Final[int] = 1440
_MAX_PREOPEN_PREVIEW_ITEMS: Final[int] = 5
_DISK_SPACE_BREAKER_KEYWORDS: Final[tuple[str, ...]] = (
    "free space",
    "min_free",
    "low disk",
    "disk space",
    "circuit breaker",
    "no space left",
    "2x_estimated",
)


@dataclass(frozen=True, slots=True)
class AlertChannelReadiness:
    """Runtime readiness of Ditto's primary macOS and SMTP email channels."""

    macos_available: bool
    macos_enabled: bool
    email_configured: bool


class AlertChannelTransport(Protocol):
    """Minimal transport port decoupling ``TieredAlertService`` from DI wiring."""

    def channel_readiness(self) -> AlertChannelReadiness:
        """Report macOS and email channel availability."""
        ...

    def send_direct(
        self,
        *,
        title: str,
        body: str,
        level: NotificationLevel,
        channels: Collection[str],
        subtitle: str | None = None,
        sound: str | None = None,
    ) -> dict[str, ChannelDeliveryResult]:
        """Deliver a structured notification to the selected channels."""
        ...


class AlertManagerTransport:
    """Concrete ``AlertChannelTransport`` adapter backed by ``AlertManager``."""

    def __init__(
        self,
        alert_manager: AlertManager,
        *,
        platform_name: str | None = None,
    ) -> None:
        self._manager = alert_manager
        self._platform_name = (
            platform_name if platform_name is not None else sys.platform
        )

    def channel_readiness(self) -> AlertChannelReadiness:
        """Report live macOS/email channel readiness from registered senders."""
        macos_sender = self._manager.get_sender("macos")
        if isinstance(macos_sender, MacOSNotificationSender):
            macos_available = macos_sender.is_supported_platform
            macos_enabled = macos_sender.is_enabled
        else:
            macos_available = self._platform_name == "darwin"
            macos_enabled = macos_sender is not None
        return AlertChannelReadiness(
            macos_available=macos_available,
            macos_enabled=macos_enabled,
            email_configured=self._manager.has_channel("email"),
        )

    def send_direct(
        self,
        *,
        title: str,
        body: str,
        level: NotificationLevel,
        channels: Collection[str],
        subtitle: str | None = None,
        sound: str | None = None,
    ) -> dict[str, ChannelDeliveryResult]:
        """Forward structured direct alert delivery to ``AlertManager``."""
        return self._manager.send_direct(
            title=title,
            body=body,
            level=level,
            channels=channels,
            subtitle=subtitle,
            sound=sound,
        )


@dataclass(frozen=True, slots=True)
class AlertPreferenceView:
    """Combined catalog metadata and persisted/default user toggle for one rule."""

    rule_key: str
    tier: AlertTier
    dedup_mode: Literal["cooldown", "once_per_day"]
    label: str
    description: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int
    updated_at: str | None


@dataclass(frozen=True, slots=True)
class AlertPreferencesSnapshot:
    """Full preferences snapshot for ``/api/v1/system/alerts/preferences``."""

    channels: AlertChannelReadiness
    rules: tuple[AlertPreferenceView, ...]


@dataclass(frozen=True, slots=True)
class AlertPreferenceUpdateItem:
    """One user preference update item validated against ``ALERT_RULE_CATALOG``."""

    rule_key: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int = 0


@dataclass(frozen=True, slots=True)
class AlertEvent:
    """Canonical event payload submitted to ``TieredAlertService.dispatch``."""

    rule_key: str
    subject_key: str
    trade_date: str
    title: str
    body: str
    subtitle: str | None = None
    now: datetime | None = None


@dataclass(frozen=True, slots=True)
class AlertDispatchOutcome:
    """Structured result of evaluating preferences, dedup, and channel delivery."""

    rule_key: str
    subject_key: str
    trade_date: str
    tier: AlertTier
    dispatched: bool
    suppressed_reason: str | None
    channel_results: dict[str, ChannelDeliveryResult]
    dispatched_at: str


@dataclass(frozen=True, slots=True)
class TestAlertReceipt:
    """Structured delivery receipt returned by ``POST /api/v1/system/alerts/test``."""

    ok: bool
    requested_channel: Literal["macos", "email", "both"]
    results: tuple[ChannelDeliveryResult, ...]
    sent_at: str


@dataclass(frozen=True, slots=True)
class Wave2SignalSummary:
    """Summary counts emitted after Wave 2 generates next-day strategy signals."""

    signal_date: date
    buy_count: int
    sell_count: int
    screened_count: int
    strategy_count: int


@dataclass(frozen=True, slots=True)
class PreopenAuctionAnomaly:
    """One pre-open 09:24 auction check candidate for a pending signal."""

    ticker: str
    name: str
    is_one_word_limit: bool = False
    is_suspended: bool = False
    gap_atr: float | None = None
    reason: str = ""
    # Set when the quotes came from the HTTP fallback, not eltdx.
    degraded_source: str | None = None
    degraded_reason: str | None = None


@dataclass(frozen=True, slots=True)
class IntradayStopBreachCandidate:
    """Intraday quote check for one holding against its preset 1R stop price."""

    ticker: str
    name: str
    last_price: float
    stop_price: float
    account_id: str | None = None
    degraded_source: str | None = None
    degraded_reason: str | None = None


@dataclass(frozen=True, slots=True)
class WatchlistBreakoutCandidate:
    """Intraday quote check for one watchlist symbol against its entry trigger."""

    ticker: str
    name: str
    last_price: float
    entry_price: float
    direction: Literal["above", "below"] = "above"
    degraded_source: str | None = None
    degraded_reason: str | None = None


_DEGRADED_SUBTITLE_SUFFIX: Final = " · 降级行情(腾讯兜底)"


def _degraded_marks(source: str | None, reason: str | None) -> tuple[str, str]:
    """``(subtitle suffix, body note)`` for a fallback quote; empty for eltdx."""
    if source is None:
        return "", ""
    return _DEGRADED_SUBTITLE_SUFFIX, (
        "行情来源降级: 主源 eltdx 不可用, 价格来自腾讯 HTTP 兜底, 请复核"
        f" ({reason or source})。"
    )


@dataclass(frozen=True, slots=True)
class UpcomingCorporateEvent:
    """PIT-visible corporate event for a current holding within 3 trading days."""

    ticker: str
    name: str
    event_type: Literal["share_unlock", "dividend_ex_date", "earnings_event"]
    event_date: date
    detail: str = ""


@dataclass(frozen=True, slots=True)
class _EffectiveRulePolicy:
    enabled: bool
    channels: tuple[str, ...]
    cooldown_minutes: int


def is_qualifying_preopen_anomaly(item: PreopenAuctionAnomaly) -> bool:
    """Return True if item is one-word, suspended, or |Gap_ATR| > 1.5."""
    return (
        item.is_one_word_limit
        or item.is_suspended
        or (item.gap_atr is not None and abs(item.gap_atr) > _PREOPEN_GAP_ATR_THRESHOLD)
    )


def _is_disk_space_breaker_detail(summary: str, detail: str) -> bool:
    combined = f"{summary} {detail}".lower()
    return any(keyword in combined for keyword in _DISK_SPACE_BREAKER_KEYWORDS)


class TieredAlertService:
    """
    Q11 Dual-Channel Tiered Alert Engine with SQLite preference & dedup persistence.

    - P0 Ops rules default to macOS + email dual-push with anti-storm cooldown.
    - P1 Decision/Risk rules default to macOS-only with once-per-day dedup.
    """

    def __init__(
        self,
        *,
        catalog_store: LakeCatalogStore,
        transport: AlertChannelTransport,
        preferences_store: AlertPreferencesStorePort | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = catalog_store
        self._preferences: AlertPreferencesStorePort = (
            preferences_store
            if preferences_store is not None
            else alert_preferences_for_root(catalog_store.state_root)
        )
        self._transport = transport
        self._clock = clock or (lambda: datetime.now(UTC))
        self._inflight_lock = threading.Lock()
        self._inflight_keys: set[tuple[str, str, str, str]] = set()

    @property
    def transport(self) -> AlertChannelTransport:
        """Expose underlying transport for scheduler legacy channel interoperability."""
        return self._transport

    def _now(self, override: datetime | None = None) -> datetime:
        ts = override if override is not None else self._clock()
        if ts.tzinfo is None:
            return ts.replace(tzinfo=UTC)
        return ts.astimezone(UTC)

    def get_preferences(self) -> AlertPreferencesSnapshot:
        """Return all 9 Q11 rule preferences merged with live channel readiness."""
        stored_by_key = {
            row.rule_key: row for row in self._preferences.list_alert_preferences()
        }
        views: list[AlertPreferenceView] = []
        for spec in ALERT_RULE_SPECS:
            row = stored_by_key.get(spec.rule_key)
            views.append(
                AlertPreferenceView(
                    rule_key=spec.rule_key,
                    tier=spec.tier,
                    dedup_mode=spec.dedup_mode,
                    label=spec.label,
                    description=spec.description,
                    enabled=row.enabled if row is not None else spec.default_enabled,
                    macos_enabled=(
                        row.macos_enabled
                        if row is not None
                        else spec.default_macos_enabled
                    ),
                    email_enabled=(
                        row.email_enabled
                        if row is not None
                        else spec.default_email_enabled
                    ),
                    cooldown_minutes=(
                        row.cooldown_minutes
                        if row is not None
                        else spec.default_cooldown_minutes
                    ),
                    updated_at=row.updated_at if row is not None else None,
                )
            )
        return AlertPreferencesSnapshot(
            channels=self._transport.channel_readiness(),
            rules=tuple(views),
        )

    def update_preferences(
        self,
        updates: Sequence[AlertPreferenceUpdateItem],
    ) -> AlertPreferencesSnapshot:
        """Validate and persist alert preference updates in ``ditto.sqlite``."""
        if not updates:
            raise AppProcessError(
                "At least one alert preference update is required",
                code="ALERT_PREFERENCES_EMPTY",
            )
        inputs: list[AlertPreferenceInput] = []
        for item in updates:
            key = item.rule_key.strip()
            if key not in ALERT_RULE_CATALOG:
                raise AppProcessError(
                    f"Unknown alert rule_key: {item.rule_key!r}",
                    code="ALERT_RULE_UNKNOWN",
                )
            if (
                item.cooldown_minutes < 0
                or item.cooldown_minutes > _MAX_COOLDOWN_MINUTES
            ):
                raise AppProcessError(
                    f"cooldown_minutes must be in [0, {_MAX_COOLDOWN_MINUTES}], "
                    f"got {item.cooldown_minutes}",
                    code="ALERT_COOLDOWN_INVALID",
                )
            inputs.append(
                AlertPreferenceInput(
                    rule_key=key,
                    enabled=item.enabled,
                    macos_enabled=item.macos_enabled,
                    email_enabled=item.email_enabled,
                    cooldown_minutes=item.cooldown_minutes,
                )
            )
        self._preferences.upsert_alert_preferences(inputs)
        return self.get_preferences()

    def _resolve_rule_policy(self, spec: AlertRuleSpec) -> _EffectiveRulePolicy:
        pref = self._preferences.get_alert_preference(spec.rule_key)
        enabled = pref.enabled if pref is not None else spec.default_enabled
        macos_enabled = (
            pref.macos_enabled if pref is not None else spec.default_macos_enabled
        )
        email_enabled = (
            pref.email_enabled if pref is not None else spec.default_email_enabled
        )
        cooldown_minutes = (
            pref.cooldown_minutes if pref is not None else spec.default_cooldown_minutes
        )
        channels: list[str] = []
        if macos_enabled:
            channels.append("macos")
        if email_enabled:
            channels.append("email")
        return _EffectiveRulePolicy(
            enabled=enabled,
            channels=tuple(channels),
            cooldown_minutes=cooldown_minutes,
        )

    def _claim_active_channels(
        self,
        *,
        spec: AlertRuleSpec,
        event: AlertEvent,
        policy: _EffectiveRulePolicy,
        now_utc: datetime,
    ) -> tuple[list[str], list[tuple[str, str, str, str]], str | None]:
        active: list[str] = []
        claimed: list[tuple[str, str, str, str]] = []
        suppressed_reason: str | None = None

        with self._inflight_lock:
            for ch in policy.channels:
                claim = (spec.rule_key, event.subject_key, event.trade_date, ch)
                if claim in self._inflight_keys:
                    suppressed_reason = suppressed_reason or "inflight_duplicate"
                    continue
                if spec.dedup_mode == "once_per_day":
                    if self._store.has_alert_dispatched_for_day(
                        rule_key=spec.rule_key,
                        subject_key=event.subject_key,
                        trade_date=event.trade_date,
                        channel=ch,
                    ):
                        suppressed_reason = suppressed_reason or "deduped_daily"
                        continue
                elif self._store.is_alert_in_cooldown(
                    rule_key=spec.rule_key,
                    subject_key=event.subject_key,
                    channel=ch,
                    cooldown_minutes=policy.cooldown_minutes,
                    now=now_utc,
                ):
                    suppressed_reason = suppressed_reason or "cooldown_active"
                    continue
                claimed.append(claim)
                active.append(ch)
            # Publish only after every dedup read succeeds.
            self._inflight_keys.update(claimed)
        return active, claimed, suppressed_reason

    def _record_receipt(
        self,
        spec: AlertRuleSpec,
        entry: AlertDispatchLogInput,
        *,
        may_have_delivered: bool,
    ) -> None:
        try:
            self._store.record_alert_dispatch(entry)
        except (InterruptedError, sqlite3.OperationalError) as error:
            match error:
                case (
                    InterruptedError()
                    | sqlite3.OperationalError(
                        sqlite_errorcode=sqlite3.SQLITE_INTERRUPT
                    )
                ):
                    pass
                case _:
                    raise
            # Only daily rules have an unambiguous receipt key. Never resend
            # the notification to recover an interrupted local write.
            if (
                not may_have_delivered
                or spec.dedup_mode != "once_per_day"
                or self._store.has_alert_dispatched_for_day(
                    rule_key=entry.rule_key,
                    subject_key=entry.subject_key,
                    trade_date=entry.trade_date,
                    channel=entry.channel,
                )
            ):
                raise
            self._store.record_alert_dispatch(entry)

    def dispatch(self, event: AlertEvent) -> AlertDispatchOutcome:
        """Evaluate preferences & dedup window, then deliver and persist audit logs."""
        spec = ALERT_RULE_CATALOG.get(event.rule_key)
        if spec is None:
            raise AppProcessError(
                f"Unknown alert rule_key: {event.rule_key!r}",
                code="ALERT_RULE_UNKNOWN",
            )
        now_utc = self._now(event.now)
        now_iso = now_utc.isoformat()
        policy = self._resolve_rule_policy(spec)

        if not policy.enabled or not policy.channels:
            reason = "rule_disabled" if not policy.enabled else "no_channels_enabled"
            return AlertDispatchOutcome(
                rule_key=spec.rule_key,
                subject_key=event.subject_key,
                trade_date=event.trade_date,
                tier=spec.tier,
                dispatched=False,
                suppressed_reason=reason,
                channel_results={},
                dispatched_at=now_iso,
            )

        active_channels, claimed_keys, suppressed_reason = self._claim_active_channels(
            spec=spec,
            event=event,
            policy=policy,
            now_utc=now_utc,
        )
        if not active_channels:
            return AlertDispatchOutcome(
                rule_key=spec.rule_key,
                subject_key=event.subject_key,
                trade_date=event.trade_date,
                tier=spec.tier,
                dispatched=False,
                suppressed_reason=suppressed_reason or "deduped",
                channel_results={},
                dispatched_at=now_iso,
            )

        channel_results: dict[str, ChannelDeliveryResult] = {}
        audit_error: Exception | None = None
        try:
            for ch in active_channels:
                # Persist each receipt before starting the next external delivery.
                result = self._transport.send_direct(
                    title=event.title,
                    body=event.body,
                    level=spec.level,
                    channels=(ch,),
                    subtitle=event.subtitle or spec.label,
                )[ch]
                channel_results[ch] = result
                entry = AlertDispatchLogInput(
                    rule_key=spec.rule_key,
                    subject_key=event.subject_key,
                    trade_date=event.trade_date,
                    channel=ch,
                    severity=spec.level.value,
                    status=result.status,
                    title=event.title,
                    body=event.body,
                    dispatched_at=now_iso,
                )
                try:
                    self._record_receipt(
                        spec,
                        entry,
                        may_have_delivered=result.ok
                        or result.status == "pending_confirmation",
                    )
                except Exception as exc:
                    # Notify the other channel before raising the audit error.
                    if audit_error is None:
                        audit_error = exc
            if audit_error is not None:
                raise audit_error
        finally:
            with self._inflight_lock:
                for claim in claimed_keys:
                    self._inflight_keys.discard(claim)

        any_sent = any(res.ok for res in channel_results.values())
        return AlertDispatchOutcome(
            rule_key=spec.rule_key,
            subject_key=event.subject_key,
            trade_date=event.trade_date,
            tier=spec.tier,
            dispatched=any_sent,
            suppressed_reason=None,
            channel_results=channel_results,
            dispatched_at=now_iso,
        )

    def send_test_alert(
        self,
        channel: Literal["macos", "email", "both"] = "both",
        *,
        title: str | None = None,
        body: str | None = None,
        now: datetime | None = None,
    ) -> TestAlertReceipt:
        """Send an immediate connectivity test bypassing rule toggles and cooldown."""
        now_utc = self._now(now)
        now_iso = now_utc.isoformat()
        trade_date = now_utc.astimezone(_SHANGHAI_TZ).date().isoformat()
        target_channels: tuple[str, ...] = (
            ("macos", "email") if channel == "both" else (channel,)
        )
        resolved_title = (title or "").strip() or "Ditto 告警通道测试"
        resolved_body = (body or "").strip() or (
            f"Ditto 本地工作站测试通知 (通道: {channel} · 时间: {now_iso})。"
        )
        delivered = self._transport.send_direct(
            title=resolved_title,
            body=resolved_body,
            level=NotificationLevel.INFO,
            channels=target_channels,
            subtitle="Connectivity Test",
        )
        ordered_results: list[ChannelDeliveryResult] = []
        for ch in target_channels:
            res = delivered[ch]
            ordered_results.append(res)
            self._store.record_alert_dispatch(
                AlertDispatchLogInput(
                    rule_key="system_test_alert",
                    subject_key=channel,
                    trade_date=trade_date,
                    channel=ch,
                    severity=NotificationLevel.INFO.value,
                    status=res.status,
                    title=resolved_title,
                    body=resolved_body,
                    dispatched_at=now_iso,
                )
            )
        return TestAlertReceipt(
            ok=bool(ordered_results) and all(item.ok for item in ordered_results),
            requested_channel=channel,
            results=tuple(ordered_results),
            sent_at=now_iso,
        )

    # ------------------------------------------------------------------
    # Domain-level Q11 P0 & P1 notification helpers
    # ------------------------------------------------------------------

    def notify_wave_failure(
        self,
        *,
        wave: str,
        target_date: str,
        detail: str,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 alert when a scheduled ingestion wave exhausts retries."""
        return self.dispatch(
            AlertEvent(
                rule_key="ops_wave_failure",
                subject_key=wave or "unknown_wave",
                trade_date=target_date,
                title=f"[Ditto P0] Wave {wave} 采集失败 ({target_date})",
                subtitle="ops_wave_failure",
                body=detail or f"Wave {wave} ingestion failed on {target_date}.",
                now=now,
            )
        )

    def notify_dq_severe(
        self,
        *,
        target_date: str,
        count: int,
        detail: str,
        wave: str | None = None,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 alert on L1 write rejections or severe L2 DQ quarantine rows."""
        return self.dispatch(
            AlertEvent(
                rule_key="ops_dq_severe",
                subject_key=wave or "dq_patrol",
                trade_date=target_date,
                title=f"[Ditto P0] 检测到 {count} 条严重 DQ 异常 ({target_date})",
                subtitle="ops_dq_severe",
                body=detail or f"{count} severe L1/L2 DQ anomalies detected.",
                now=now,
            )
        )

    def notify_backup_failure(
        self,
        *,
        summary: str,
        detail: str,
        target_date: str | None = None,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 backup failure or 2 GiB low-disk circuit breaker alert."""
        now_utc = self._now(now)
        resolved_date = (
            target_date or now_utc.astimezone(_SHANGHAI_TZ).date().isoformat()
        )
        is_disk_breaker = _is_disk_space_breaker_detail(summary, detail)
        rule_key = (
            "ops_disk_low_circuit_breaker" if is_disk_breaker else "ops_backup_failure"
        )
        title = (
            f"[Ditto P0] 磁盘空间熔断: {summary}"
            if is_disk_breaker
            else f"[Ditto P0] SQLite 热备失败: {summary}"
        )
        return self.dispatch(
            AlertEvent(
                rule_key=rule_key,
                subject_key="workstation_backup",
                trade_date=resolved_date,
                title=title,
                subtitle=rule_key,
                body=detail or summary,
                now=now_utc,
            )
        )

    def on_backup_failure(self, summary: str, detail: str) -> AlertDispatchOutcome:
        """Callback matching ``WorkstationBackupService(on_failure_alert=...)``."""
        return self.notify_backup_failure(summary=summary, detail=detail)

    def notify_wave2_signals_ready(
        self,
        summary: Wave2SignalSummary,
        *,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P1 20:20 Wave 2 summary with buy/sell/screened counts."""
        day_iso = summary.signal_date.isoformat()
        return self.dispatch(
            AlertEvent(
                rule_key="decision_wave2_signals_ready",
                subject_key="wave2_summary",
                trade_date=day_iso,
                title=f"Ditto 信号就绪 ({day_iso})",
                subtitle=f"活跃策略 {summary.strategy_count}",
                body=(
                    f"待核对 买 {summary.buy_count} / 卖 {summary.sell_count} · "
                    f"排雷 {summary.screened_count} (策略数 {summary.strategy_count})"
                ),
                now=now,
            )
        )

    def notify_preopen_auction_anomalies(
        self,
        trade_date: date,
        anomalies: Sequence[PreopenAuctionAnomaly],
        *,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome | None:
        """Dispatch P1 09:24 alert strictly when qualifying auction anomalies exist."""
        qualifying = [item for item in anomalies if is_qualifying_preopen_anomaly(item)]
        if not qualifying:
            return None
        day_iso = trade_date.isoformat()
        parts: list[str] = []
        for item in qualifying[:_MAX_PREOPEN_PREVIEW_ITEMS]:
            flags: list[str] = []
            if item.is_one_word_limit:
                flags.append("一字板")
            if item.is_suspended:
                flags.append("停牌")
            if (
                item.gap_atr is not None
                and abs(item.gap_atr) > _PREOPEN_GAP_ATR_THRESHOLD
            ):
                flags.append(f"Gap_ATR={item.gap_atr:+.2f}")
            if item.reason:
                flags.append(item.reason)
            parts.append(f"{item.ticker} {item.name} ({'/'.join(flags)})")
        overflow = (
            f" 等共 {len(qualifying)} 只"
            if len(qualifying) > _MAX_PREOPEN_PREVIEW_ITEMS
            else ""
        )
        degraded = next((item for item in qualifying if item.degraded_source), None)
        degraded_suffix, degraded_note = _degraded_marks(
            degraded.degraded_source if degraded is not None else None,
            degraded.degraded_reason if degraded is not None else None,
        )
        return self.dispatch(
            AlertEvent(
                rule_key="decision_preopen_auction_anomaly",
                subject_key="preopen_batch",
                trade_date=day_iso,
                title=f"Ditto 盘前竞价异常 ({day_iso})",
                subtitle=f"{len(qualifying)} 只待执行信号触发拦截" + degraded_suffix,
                body="; ".join(parts) + overflow + degraded_note,
                now=now,
            )
        )

    def notify_intraday_quotes_unavailable(
        self,
        *,
        check: str,
        detail: str,
        target_date: str,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 alert when eltdx and the fallback are both blind."""
        return self.dispatch(
            AlertEvent(
                rule_key="ops_intraday_quotes_unavailable",
                subject_key=check,
                trade_date=target_date,
                title=f"[Ditto P0] 盘中行情不可用: {check} ({target_date})",
                subtitle="ops_intraday_quotes_unavailable",
                body=detail,
                now=now,
            )
        )

    def notify_upstream_circuit_open(
        self,
        *,
        provider: str,
        reason: str,
        target_date: str | None = None,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 alert when the upstream transport circuit breaker opens."""
        resolved_now = now or datetime.now(_SHANGHAI_TZ)
        day_iso = (
            target_date or resolved_now.astimezone(_SHANGHAI_TZ).date().isoformat()
        )
        return self.dispatch(
            AlertEvent(
                rule_key="ops_upstream_circuit_open",
                subject_key=provider,
                trade_date=day_iso,
                title=f"[Ditto P0] 上游数据源熔断器开启: {provider}",
                subtitle="ops_upstream_circuit_open",
                body=reason,
                now=resolved_now,
            )
        )

    def notify_intraday_1r_stop_breach(
        self,
        trade_date: date,
        candidate: IntradayStopBreachCandidate,
        *,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome | None:
        """Dispatch P1 alert on holding 1R stop breach (max 1/symbol/day)."""
        if candidate.stop_price <= 0.0 or candidate.last_price > candidate.stop_price:
            return None
        day_iso = trade_date.isoformat()
        acct_note = f" [{candidate.account_id}]" if candidate.account_id else ""
        degraded_suffix, degraded_note = _degraded_marks(
            candidate.degraded_source, candidate.degraded_reason
        )
        subtitle = (
            f"现价 {candidate.last_price:.2f} <= 止损 {candidate.stop_price:.2f}"
            + degraded_suffix
        )
        return self.dispatch(
            AlertEvent(
                rule_key="decision_intraday_1r_stop_breach",
                subject_key=candidate.ticker.strip().upper(),
                trade_date=day_iso,
                title=f"Ditto 1R 止损预警: {candidate.ticker} {candidate.name}",
                subtitle=subtitle,
                body=(
                    f"{candidate.ticker} {candidate.name}{acct_note} "
                    f"现价 {candidate.last_price:.2f} 已跌破预设 1R 止损价 "
                    f"{candidate.stop_price:.2f}。{degraded_note}"
                ),
                now=now,
            )
        )

    def notify_watchlist_entry_breakout(
        self,
        trade_date: date,
        candidate: WatchlistBreakoutCandidate,
        *,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome | None:
        """Dispatch P1 alert on watchlist entry breakout (max 1/symbol/day)."""
        if candidate.entry_price <= 0.0:
            return None
        triggered = (
            candidate.last_price >= candidate.entry_price
            if candidate.direction == "above"
            else candidate.last_price <= candidate.entry_price
        )
        if not triggered:
            return None
        day_iso = trade_date.isoformat()
        is_above = candidate.direction == "above"
        op_label = "突破" if is_above else "跌破"
        level_label = "计划入场线" if is_above else "计划止损/下沿位"
        title_prefix = "Ditto 自选入场提醒" if is_above else "Ditto 自选止损提醒"
        base_subject = candidate.ticker.strip().upper()
        subject_key = base_subject if is_above else f"{base_subject}:below"
        degraded_suffix, degraded_note = _degraded_marks(
            candidate.degraded_source, candidate.degraded_reason
        )
        subtitle = (
            f"现价 {candidate.last_price:.2f} {op_label} {candidate.entry_price:.2f}"
            + degraded_suffix
        )
        return self.dispatch(
            AlertEvent(
                rule_key="decision_watchlist_entry_breakout",
                subject_key=subject_key,
                trade_date=day_iso,
                title=f"{title_prefix}: {candidate.ticker} {candidate.name}",
                subtitle=subtitle,
                body=(
                    f"自选股 {candidate.ticker} {candidate.name} 现价 "
                    f"{candidate.last_price:.2f} 已{op_label}{level_label} "
                    f"{candidate.entry_price:.2f}。{degraded_note}"
                ),
                now=now,
            )
        )

    def notify_upcoming_corporate_events_3d(
        self,
        trade_date: date,
        events: Sequence[UpcomingCorporateEvent],
        *,
        now: datetime | None = None,
    ) -> tuple[AlertDispatchOutcome, ...]:
        """Dispatch P1 reminders for holding corporate events in next 3 trading days."""
        if not events:
            return ()
        day_iso = trade_date.isoformat()
        labels = {
            "share_unlock": "限售解禁",
            "dividend_ex_date": "分红除权",
            "earnings_event": "业绩预告/快报窗",
        }
        outcomes: list[AlertDispatchOutcome] = []
        failures: list[OSError | sqlite3.Error] = []
        for ev in events:
            ev_label = labels.get(ev.event_type, ev.event_type)
            ev_day = ev.event_date.isoformat()
            subject_key = f"{ev.ticker.strip().upper()}:{ev.event_type}:{ev_day}"
            detail_suffix = f" ({ev.detail})" if ev.detail else ""
            event = AlertEvent(
                rule_key="decision_upcoming_corporate_events_3d",
                subject_key=subject_key,
                trade_date=day_iso,
                title=f"Ditto 持仓事件前瞻: {ev.ticker} {ev.name}",
                subtitle=f"{ev_label} · {ev_day}",
                body=(
                    f"持仓标的 {ev.ticker} {ev.name} 将于 "
                    f"{ev_day} 迎来{ev_label}{detail_suffix}。"
                ),
                now=now,
            )
            try:
                outcomes.append(self.dispatch(event))
            except (OSError, sqlite3.Error) as exc:
                # Each holding must pass its own dedup check. Keep the job failed.
                failures.append(exc)
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup("Corporate event notification failures", failures)
        return tuple(outcomes)

    def notify_calendar_hole_detected(
        self,
        *,
        target_date: str,
        hole_summary: str,
        hole_count: int,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 alert when C0/C1 grid tables report internal calendar holes."""
        return self.dispatch(
            AlertEvent(
                rule_key="ops_calendar_hole_detected",
                subject_key=f"calendar_holes:{hole_count}",
                trade_date=target_date,
                title=f"Ditto 核心表检出交易日空洞 ({hole_count} 个缺口)",
                subtitle=f"交易日 {target_date} · 建议执行 ditto data heal-holes",
                body=(
                    f"C0/C1 核心数据表检测到 {hole_count} 个内部交易日空洞: "
                    f"{hole_summary}。请执行 ditto data heal-holes 自愈补洞。"
                ),
                now=now,
            )
        )

    def notify_historical_tamper_blocked(
        self,
        *,
        dataset_key: str,
        target_date: str,
        detail: str,
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P0 alert when L1 historical tamper breaker blocks a mass rewrite."""
        return self.dispatch(
            AlertEvent(
                rule_key="ops_historical_tamper_blocked",
                subject_key=f"historical_tamper:{dataset_key}",
                trade_date=target_date,
                title=f"Ditto 已拦截历史数据大批删改: {dataset_key}",
                subtitle=f"L1_HISTORICAL_TAMPER_SUSPECT · {target_date}",
                body=(
                    f"写入防篡改熔断拦截了 {dataset_key} 对已封账历史分区的异常删改, "
                    f"原分区已完整保留: {detail}"
                ),
                now=now,
            )
        )

    def notify_strategy_partial_hold(
        self,
        *,
        target_date: str,
        emitted_strategies: Sequence[str],
        held_details: Sequence[str],
        now: datetime | None = None,
    ) -> AlertDispatchOutcome:
        """Dispatch P1 alert when some strategies emit while others wait for Wave 3."""
        emitted_str = ", ".join(emitted_strategies) if emitted_strategies else "无"
        held_str = "; ".join(held_details) if held_details else "无"
        return self.dispatch(
            AlertEvent(
                rule_key="decision_strategy_partial_hold",
                subject_key=f"partial_hold:{target_date}",
                trade_date=target_date,
                title=(
                    f"Ditto 部分策略已出单 ({len(emitted_strategies)}) / "
                    f"部分挂起待补发 ({len(held_details)})"
                ),
                subtitle=f"交易日 {target_date} · 等待 Wave 3 (22:15) 补跑",
                body=(
                    f"已正常出单策略: {emitted_str}; "
                    f"挂起待 Wave 3 补发策略: {held_str}。"
                ),
                now=now,
            )
        )


__all__ = [
    "AlertChannelReadiness",
    "AlertChannelTransport",
    "AlertDispatchOutcome",
    "AlertEvent",
    "AlertManagerTransport",
    "AlertPreferenceUpdateItem",
    "AlertPreferenceView",
    "AlertPreferencesSnapshot",
    "IntradayStopBreachCandidate",
    "PreopenAuctionAnomaly",
    "TestAlertReceipt",
    "TieredAlertService",
    "UpcomingCorporateEvent",
    "WatchlistBreakoutCandidate",
    "Wave2SignalSummary",
    "is_qualifying_preopen_anomaly",
]
