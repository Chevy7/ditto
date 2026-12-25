"""Tushare rate limiting powered by ``pyrate-limiter`` (GCRA + MonotonicClock)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from zoneinfo import ZoneInfo

from pyrate_limiter import (
    GCRA,
    AbstractClock,
    Duration,
    InMemoryStateStore,
    MonotonicClock,
    Rate,
    RateItem,
    StateBucket,
    StateStore,
)

from ditto_data.sources.base import SourceRateLimitError

__all__ = [
    "TushareAPIGroup",
    "TushareRateLimitConfig",
    "TushareRateLimiter",
    "get_shared_rate_limiter",
    "reset_shared_rate_limiters",
]


# ============ API 端点分组 ============
class TushareAPIGroup(Enum):
    """Tushare API 分组（用于不同限流策略）."""

    BASIC = "basic"  # 基础接口（trade_cal, pro_bar等）
    DAILY = "daily"  # 日线数据接口
    DERIVED = "derived"  # 衍生数据接口
    SPECIAL = "special"  # 特殊接口（限流更严格）


# ============ 限流配置预设 ============
@dataclass(frozen=True)
class TushareRateLimitConfig:
    """
    Tushare 限流配置.

    档位按 transport 权益区分（#431，官方积分频次表 doc_id=290）：

    - ``free``/``paid`` 是代理 transport（t.xiaodefa.top）承诺的档位
      （200/1000 每分钟），不是官方账号积分档，不得冒充；代理 paid 的
      1000/分高于官方任何积分档（15000 积分为 500/分）。
    - 官方直连账号用 ``official_120``（120 积分 50/分）或
      ``official_15000``（15000 积分 500/分）；官方表只给每分钟总额，
      未核实的接口级细分不虚构，分组限流等于全局值。
    - 实际账号权益以实测为准；已知文档冲突（index_dailybasic 专页 2000
      积分与积分总目录 4000 积分不一致）如实记录，不择一宣称。
    """

    # 全局限流（所有请求）
    global_rate: int = 200  # 请求/分钟
    global_window: int = 60  # 秒

    # 分组限流
    daily_rate: int = 100  # 日线接口限制
    daily_window: int = 60

    derived_rate: int = 50  # 衍生接口限制
    derived_window: int = 60

    special_rate: int = 20  # 特殊接口限制
    special_window: int = 60

    # 每日总量预算（官方直连档位；None = 无日总量约束，如代理 transport）
    # #507 G1：官方按「次/天」计日总量，客户端预算计数在耗尽前拒绝请求，
    # 避免日中把配额烧在注定被服务端拒绝的调用上。按北京时间日历日重置。
    daily_quota: int | None = None

    @classmethod
    def free(cls) -> TushareRateLimitConfig:
        """代理 transport 免费档（200/分，保守）."""
        return cls(
            global_rate=200,
            daily_rate=100,
            derived_rate=50,
            special_rate=20,
        )

    @classmethod
    def paid(cls) -> TushareRateLimitConfig:
        """
        代理 transport 付费档（1000/分，宽松）.

        注意：高于官方 15000 积分档的 500/分；账号实际积分档为 15000 时
        应选 ``official_15000`` 或显式覆盖 global_rate。
        """
        return cls(
            global_rate=1000,
            daily_rate=500,
            derived_rate=200,
            special_rate=100,
        )

    @classmethod
    def conservative(cls) -> TushareRateLimitConfig:
        """超保守配置（避免触发限流）."""
        return cls(
            global_rate=150,
            daily_rate=80,
            derived_rate=30,
            special_rate=10,
        )

    @classmethod
    def official_120(cls) -> TushareRateLimitConfig:
        """官方 120 积分档（50/分）."""
        return cls(
            global_rate=50,
            daily_rate=50,
            derived_rate=50,
            special_rate=50,
            daily_quota=100_000,
        )

    @classmethod
    def official_15000(cls) -> TushareRateLimitConfig:
        """官方 15000 积分档（500/分）."""
        return cls(
            global_rate=500,
            daily_rate=500,
            derived_rate=500,
            special_rate=500,
            daily_quota=100_000,
        )


def _preview_retry_after_ms(bucket: StateBucket, now_ms: int, weight: int = 1) -> int:
    """Inspect a ``StateBucket`` without mutating state; return 0 if admissible."""
    state = bucket.store.read(bucket.algorithm, bucket.rates)
    if not isinstance(state, tuple):  # pragma: no cover - sync stores only
        return 0
    _, decision = bucket.algorithm.step(bucket.rates, state, now_ms, weight)
    if decision.allowed:
        return 0
    return max(1, int(decision.retry_after_ms or 1))


# ============ 限流器管理器 ============
class TushareRateLimiter:
    """
    Tushare 多级限流器（基于 ``pyrate-limiter`` GCRA + MonotonicClock）.

    - 使用整数微秒级 ``GCRA`` 精确计算 ``retry_after_ms``，消除 0.1s 盲轮询；
    - 通过可注入的 ``store_factory`` 为跨进程 ``SQLiteBucket`` 保留标准接缝；
    - 锁内原子预检全局 + 分组桶，分组受限时绝不浪费全局令牌；休眠发生在锁外。
    """

    def __init__(
        self,
        config: TushareRateLimitConfig,
        *,
        clock: AbstractClock | None = None,
        sleep: Callable[[float], None] = time.sleep,
        store_factory: Callable[[str], StateStore] | None = None,
    ) -> None:
        self._config = config
        self._clock: AbstractClock = clock or MonotonicClock()
        self._sleep = sleep
        make_store: Callable[[str], StateStore] = store_factory or (
            lambda _scope: InMemoryStateStore()
        )
        self._global_bucket = StateBucket(
            [Rate(config.global_rate, int(config.global_window * Duration.SECOND))],
            algorithm=GCRA(),
            store=make_store("global"),
            clock=self._clock,
        )
        self._group_buckets: dict[TushareAPIGroup, StateBucket] = {
            TushareAPIGroup.DAILY: StateBucket(
                [Rate(config.daily_rate, int(config.daily_window * Duration.SECOND))],
                algorithm=GCRA(),
                store=make_store(TushareAPIGroup.DAILY.value),
                clock=self._clock,
            ),
            TushareAPIGroup.DERIVED: StateBucket(
                [
                    Rate(
                        config.derived_rate,
                        int(config.derived_window * Duration.SECOND),
                    )
                ],
                algorithm=GCRA(),
                store=make_store(TushareAPIGroup.DERIVED.value),
                clock=self._clock,
            ),
            TushareAPIGroup.SPECIAL: StateBucket(
                [
                    Rate(
                        config.special_rate,
                        int(config.special_window * Duration.SECOND),
                    )
                ],
                algorithm=GCRA(),
                store=make_store(TushareAPIGroup.SPECIAL.value),
                clock=self._clock,
            ),
        }

        # 日配额计数（北京时间日历日重置；官方档位专用，#507 G1）
        self._daily_quota_count = 0
        self._daily_quota_date: date | None = None
        self._lock = threading.Lock()

    def _try_acquire_unlocked(
        self,
        group: TushareAPIGroup,
        *,
        consume_daily_quota: bool,
    ) -> tuple[bool, int]:
        raw_now = self._clock.now()
        if not isinstance(raw_now, int):  # pragma: no cover - sync clocks only
            msg = "TushareRateLimiter requires a synchronous integer clock"
            raise TypeError(msg)
        now_ms = raw_now
        global_wait = _preview_retry_after_ms(self._global_bucket, now_ms)
        group_bucket = self._group_buckets.get(group)
        group_wait = (
            _preview_retry_after_ms(group_bucket, now_ms)
            if group_bucket is not None
            else 0
        )
        wait_ms = max(global_wait, group_wait)
        if wait_ms > 0:
            return False, wait_ms

        if consume_daily_quota:
            self._assert_daily_quota_available_unlocked()

        global_item = RateItem("global", now_ms, weight=1)
        if self._global_bucket.put(global_item) is not True:
            retry_ms = self._global_bucket.waiting(global_item)
            return False, max(1, int(retry_ms)) if isinstance(retry_ms, int) else 1
        if group_bucket is not None:
            group_item = RateItem(group.value, now_ms, weight=1)
            if group_bucket.put(group_item) is not True:
                retry_ms = group_bucket.waiting(group_item)
                return False, max(1, int(retry_ms)) if isinstance(retry_ms, int) else 1

        if consume_daily_quota:
            self._consume_daily_quota_unlocked()
        return True, 0

    def check_limit(self, group: TushareAPIGroup) -> bool:
        """
        检查是否超过限流（非阻塞尝试消费 1 个全局+分组令牌）.

        Returns:
            True if under limit and admitted, False otherwise.

        """
        with self._lock:
            admitted, _ = self._try_acquire_unlocked(group, consume_daily_quota=False)
            return admitted

    def wait_if_needed(self, group: TushareAPIGroup) -> None:
        """等待直到可以请求（线程安全，按 GCRA 精确退避等待，锁外休眠）."""
        while True:
            with self._lock:
                self._assert_daily_quota_available_unlocked()
                admitted, wait_ms = self._try_acquire_unlocked(
                    group, consume_daily_quota=True
                )
                if admitted:
                    return
            self._sleep(max(wait_ms, 1) / 1000.0)

    @property
    def daily_quota_used(self) -> int:
        """当前日历日（北京时间）已消费的日配额请求数."""
        with self._lock:
            return self._daily_quota_count

    def _consume_daily_quota(self) -> None:
        with self._lock:
            self._consume_daily_quota_unlocked()

    def _assert_daily_quota_available_unlocked(self) -> None:
        quota = self._config.daily_quota
        if quota is None:
            return
        today = datetime.now(tz=ZoneInfo("Asia/Shanghai")).date()
        if self._daily_quota_date != today:
            self._daily_quota_date = today
            self._daily_quota_count = 0
        if self._daily_quota_count >= quota:
            raise SourceRateLimitError(
                message=(
                    f"Tushare daily quota exhausted: {quota}/{quota} requests "
                    + "used (official daily budget); quota resets at Beijing "
                    + "midnight — resume tomorrow or switch transport profile"
                ),
                source="tushare",
            )

    def _consume_daily_quota_unlocked(self) -> None:
        """
        日配额预算计数（#507 G1，官方直连档位）.

        耗尽即抛 :class:`SourceRateLimitError`（与官方服务端「每天最多访问」
        同类错误、客户端提前拒绝），避免继续发送注定被拒的请求；
        代理档位 ``daily_quota=None`` 无此约束。
        """
        if self._config.daily_quota is None:
            return
        self._assert_daily_quota_available_unlocked()
        self._daily_quota_count += 1


_SHARED_LIMITERS_LOCK = threading.Lock()
_SHARED_LIMITERS: dict[TushareRateLimitConfig, TushareRateLimiter] = {}


def get_shared_rate_limiter(config: TushareRateLimitConfig) -> TushareRateLimiter:
    """Return a process-wide thread-safe ``TushareRateLimiter`` for ``config``."""
    with _SHARED_LIMITERS_LOCK:
        limiter = _SHARED_LIMITERS.get(config)
        if limiter is None:
            limiter = TushareRateLimiter(config)
            _SHARED_LIMITERS[config] = limiter
        return limiter


def reset_shared_rate_limiters() -> None:
    """Clear cached process-wide rate limiters (intended for unit tests)."""
    with _SHARED_LIMITERS_LOCK:
        _SHARED_LIMITERS.clear()
