"""Tests for TushareRateLimiter and related classes."""

from ditto_data.sources.tushare.transport.rate_limiter import (
    TushareAPIGroup,
    TushareRateLimitConfig,
    TushareRateLimiter,
)


class TestTushareAPIGroup:
    """Tests for TushareAPIGroup enum."""

    def test_api_group_values(self) -> None:
        """Test API group has correct values."""
        assert TushareAPIGroup.BASIC.value == "basic"
        assert TushareAPIGroup.DAILY.value == "daily"
        assert TushareAPIGroup.DERIVED.value == "derived"
        assert TushareAPIGroup.SPECIAL.value == "special"


class TestTushareRateLimitConfig:
    """Tests for TushareRateLimitConfig."""

    def test_default_values(self) -> None:
        """Test default configuration values."""
        config = TushareRateLimitConfig()
        assert config.global_rate == 200
        assert config.global_window == 60
        assert config.daily_rate == 100
        assert config.derived_rate == 50
        assert config.special_rate == 20

    def test_free_preset(self) -> None:
        """Test free tier preset."""
        config = TushareRateLimitConfig.free()
        assert config.global_rate == 200
        assert config.daily_rate == 100
        assert config.derived_rate == 50
        assert config.special_rate == 20

    def test_paid_preset(self) -> None:
        """Test paid tier preset."""
        config = TushareRateLimitConfig.paid()
        assert config.global_rate == 1000
        assert config.daily_rate == 500
        assert config.derived_rate == 200
        assert config.special_rate == 100

    def test_conservative_preset(self) -> None:
        """Test conservative preset."""
        config = TushareRateLimitConfig.conservative()
        assert config.global_rate == 150
        assert config.daily_rate == 80
        assert config.derived_rate == 30
        assert config.special_rate == 10

    def test_official_120_preset_matches_official_quota(self) -> None:
        """官方 120 积分档 50/分；官方表只给总额，分组不虚构细分."""
        config = TushareRateLimitConfig.official_120()
        assert config.global_rate == 50
        assert config.daily_rate == 50
        assert config.derived_rate == 50
        assert config.special_rate == 50
        # 日配额预算（#507 G1）：官方档位有日总量约束
        assert config.daily_quota == 100_000

    def test_official_15000_preset_matches_official_quota(self) -> None:
        """官方 15000 积分档 500/分，低于代理 paid 的 1000/分."""
        config = TushareRateLimitConfig.official_15000()
        assert config.global_rate == 500
        assert config.daily_rate == 500
        assert config.derived_rate == 500
        assert config.special_rate == 500
        assert config.daily_quota == 100_000

    def test_proxy_presets_have_no_daily_quota(self) -> None:
        """代理 transport 档位无日总量承诺，daily_quota=None."""
        assert TushareRateLimitConfig.free().daily_quota is None
        assert TushareRateLimitConfig.paid().daily_quota is None
        assert TushareRateLimitConfig.conservative().daily_quota is None


class TestTushareRateLimiter:
    """Tests for TushareRateLimiter."""

    def test_init_with_config(self) -> None:
        """Test initialization with config."""
        config = TushareRateLimitConfig(global_rate=10, global_window=60)
        limiter = TushareRateLimiter(config)
        assert limiter is not None

    def test_check_limit_basic(self) -> None:
        """Test basic rate limiting."""
        config = TushareRateLimitConfig(global_rate=2, global_window=60)
        limiter = TushareRateLimiter(config)

        # First request should pass
        assert limiter.check_limit(TushareAPIGroup.BASIC) is True

        # Second request should pass
        assert limiter.check_limit(TushareAPIGroup.BASIC) is True

        # Third request should fail
        assert limiter.check_limit(TushareAPIGroup.BASIC) is False

    def test_multi_level_rate_limiting(self) -> None:
        """Test multi-level rate limiting."""
        config = TushareRateLimitConfig(
            global_rate=10,
            global_window=60,
            daily_rate=5,
            daily_window=60,
            derived_rate=2,
            derived_window=60,
        )
        limiter = TushareRateLimiter(config)

        # Use up daily quota
        for _ in range(5):
            assert limiter.check_limit(TushareAPIGroup.DAILY) is True

        # Daily should be exhausted even though global has capacity
        assert limiter.check_limit(TushareAPIGroup.DAILY) is False

        # But derived should still work (separate quota)
        assert limiter.check_limit(TushareAPIGroup.DERIVED) is True

    def test_wait_if_needed(self) -> None:
        """Test wait_if_needed blocks when limit exceeded."""
        config = TushareRateLimitConfig(global_rate=1, global_window=1)
        limiter = TushareRateLimiter(config)

        # First call should not block
        limiter.wait_if_needed(TushareAPIGroup.BASIC)

        # Second call should block (we won't actually wait in test)
        # In real scenario, this would sleep until window resets

    def test_daily_quota_exhaustion_raises(self) -> None:
        """日配额耗尽抛 SourceRateLimitError，不发注定被拒的请求（#507 G1）."""
        import pytest
        from ditto_data.sources.base import SourceRateLimitError

        config = TushareRateLimitConfig(
            global_rate=100,
            global_window=60,
            daily_quota=3,
        )
        limiter = TushareRateLimiter(config)

        for _ in range(3):
            limiter.wait_if_needed(TushareAPIGroup.BASIC)

        with pytest.raises(SourceRateLimitError, match="daily quota exhausted"):
            limiter.wait_if_needed(TushareAPIGroup.BASIC)
        assert limiter.daily_quota_used == 3

    def test_daily_quota_resets_on_new_calendar_day(self) -> None:
        """北京时间日历日切换后计数归零."""
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        config = TushareRateLimitConfig(
            global_rate=100, global_window=60, daily_quota=2
        )
        limiter = TushareRateLimiter(config)
        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        assert limiter.daily_quota_used == 2

        # 模拟跨日：内部日期戳指到昨天
        limiter._daily_quota_date = datetime.now(
            tz=ZoneInfo("Asia/Shanghai")
        ).date() - timedelta(days=1)

        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        assert limiter.daily_quota_used == 1

    def test_none_daily_quota_never_raises(self) -> None:
        """daily_quota=None（代理档位）不做日预算计数."""
        config = TushareRateLimitConfig(global_rate=1000, global_window=60)
        limiter = TushareRateLimiter(config)

        for _ in range(50):
            limiter.wait_if_needed(TushareAPIGroup.BASIC)

        assert limiter.daily_quota_used == 0

    def test_wait_if_needed_uses_exact_gcra_sleep_with_injected_clock(self) -> None:
        """GCRA computes exact retry_after delay without 0.1s blind polling."""
        from pyrate_limiter import AbstractClock

        class _ManualClock(AbstractClock):
            def __init__(self, start_ms: int = 100_000) -> None:
                self.now_ms = start_ms

            def now(self) -> int:
                return self.now_ms

        clock = _ManualClock()
        sleeps: list[float] = []

        def _fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock.now_ms += round(seconds * 1000)

        config = TushareRateLimitConfig(global_rate=2, global_window=10)
        limiter = TushareRateLimiter(config, clock=clock, sleep=_fake_sleep)

        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        assert sleeps == []

        # 3rd call must sleep exactly 5.0s (10s / 2), in a single sleep (not 50x 0.1s)
        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        assert sleeps == [5.0]

    def test_group_denial_does_not_burn_global_permit(self) -> None:
        """Failed group check must not leak a permit from the global bucket."""
        from pyrate_limiter import AbstractClock

        class _FrozenClock(AbstractClock):
            def now(self) -> int:
                return 50_000

        config = TushareRateLimitConfig(
            global_rate=3,
            global_window=60,
            special_rate=1,
            special_window=60,
            derived_rate=3,
            derived_window=60,
        )
        limiter = TushareRateLimiter(config, clock=_FrozenClock())

        assert limiter.check_limit(TushareAPIGroup.SPECIAL) is True
        # Rejected by special bucket twice; must not consume global permits
        assert limiter.check_limit(TushareAPIGroup.SPECIAL) is False
        assert limiter.check_limit(TushareAPIGroup.SPECIAL) is False
        # Remaining 2 global permits must still be available for DERIVED
        assert limiter.check_limit(TushareAPIGroup.DERIVED) is True
        assert limiter.check_limit(TushareAPIGroup.DERIVED) is True
        assert limiter.check_limit(TushareAPIGroup.DERIVED) is False

    def test_concurrent_threads_respect_global_rate_limit(self) -> None:
        """Concurrent threads sharing TushareRateLimiter obey global rate limit."""
        from concurrent.futures import ThreadPoolExecutor

        from pyrate_limiter import AbstractClock

        class _FrozenClock(AbstractClock):
            def now(self) -> int:
                return 10_000

        config = TushareRateLimitConfig(global_rate=10, global_window=60)
        limiter = TushareRateLimiter(config, clock=_FrozenClock())

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(
                    lambda _: limiter.check_limit(TushareAPIGroup.BASIC),
                    range(40),
                )
            )
        assert sum(results) == 10

    def test_put_rejection_on_shared_store_does_not_admit_or_burn_daily_quota(
        self,
    ) -> None:
        """If shared StateStore rejects put() after read(), retry & keep quota."""
        from pyrate_limiter import AbstractClock, Decision, InMemoryStateStore

        class _ManualClock(AbstractClock):
            def __init__(self) -> None:
                self.now_ms = 10_000

            def now(self) -> int:
                return self.now_ms

        class _RacyStore(InMemoryStateStore):
            def __init__(self) -> None:
                super().__init__()
                self.reject_next = True

            def check(self, algorithm, rates, now, weight):
                if self.reject_next:
                    self.reject_next = False
                    return Decision(failing_rate=rates[0], retry_after_ms=250)
                return super().check(algorithm, rates, now, weight)

        clock = _ManualClock()
        sleeps: list[float] = []

        def _sleep(sec: float) -> None:
            sleeps.append(sec)
            clock.now_ms += round(sec * 1000)

        stores: dict[str, _RacyStore] = {}

        def _factory(scope: str) -> _RacyStore:
            store = _RacyStore()
            stores[scope] = store
            return store

        config = TushareRateLimitConfig(global_rate=5, global_window=60, daily_quota=10)
        limiter = TushareRateLimiter(
            config, clock=clock, sleep=_sleep, store_factory=_factory
        )

        # check_limit must return False when put() is rejected by concurrent store
        assert limiter.check_limit(TushareAPIGroup.BASIC) is False
        assert limiter.daily_quota_used == 0

        # wait_if_needed must sleep exact retry_after_ms and burn only 1 daily quota
        stores["global"].reject_next = True
        limiter.wait_if_needed(TushareAPIGroup.BASIC)
        assert sleeps == [0.25]
        assert limiter.daily_quota_used == 1
