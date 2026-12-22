"""MinIntervalThrottle 单测 — 数据源 client 共享节流器（#516）."""

from __future__ import annotations

import pytest
from ditto_data.sources import throttle as throttle_module
from ditto_data.sources.throttle import MinIntervalThrottle


class TestMinIntervalThrottle:
    def _fake_clock(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[dict[str, float], list[float]]:
        clock = {"now": 100.0}
        sleeps: list[float] = []

        def _fake_monotonic() -> float:
            return clock["now"]

        def _fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock["now"] += seconds

        monkeypatch.setattr(throttle_module.time, "monotonic", _fake_monotonic)
        monkeypatch.setattr(throttle_module.time, "sleep", _fake_sleep)
        return clock, sleeps

    def test_first_wait_does_not_sleep(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """首个请求无间隔要求."""
        _clock, sleeps = self._fake_clock(monkeypatch)
        throttle = MinIntervalThrottle(0.5)

        throttle.wait()

        assert sleeps == []

    def test_spaces_request_starts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """相邻请求起点间隔不足时补满（mock 时钟）."""
        clock, sleeps = self._fake_clock(monkeypatch)
        throttle = MinIntervalThrottle(0.5)

        throttle.wait()
        clock["now"] += 0.1  # 只过了 0.1s
        throttle.wait()  # 需补 0.4s

        assert sleeps == [pytest.approx(0.4)]

    def test_zero_interval_disables(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """min_interval=0 显式禁用，从不阻塞."""
        _clock, sleeps = self._fake_clock(monkeypatch)
        throttle = MinIntervalThrottle(0.0)

        throttle.wait()
        throttle.wait()

        assert sleeps == []

    def test_negative_interval_clamped_to_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """负间隔钳到 0（禁用），不回绕成永久等待."""
        _clock, sleeps = self._fake_clock(monkeypatch)

        MinIntervalThrottle(-1.0).wait()

        assert sleeps == []

    def test_runtime_raise_takes_effect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """min_interval 可运行时上调（fuyao 限流自适应路径依赖此行为）."""
        clock, sleeps = self._fake_clock(monkeypatch)
        throttle = MinIntervalThrottle(0.1)

        throttle.wait()
        clock["now"] += 0.15
        throttle.wait()  # 间隔已满，不睡
        throttle.min_interval = 0.4  # 限流后上调
        throttle.wait()  # 距上次起点 0s（mock 时钟）→ 需补 0.4s

        assert sleeps == [pytest.approx(0.4)]

    def test_runtime_raise_during_sleep_is_honored_on_wakeup(self) -> None:
        """Concurrent fuyao 429 backoff raising min_interval during sleep is obeyed."""
        from pyrate_limiter import AbstractClock

        class _Clock(AbstractClock):
            def __init__(self) -> None:
                self.now_ms = 10_000

            def now(self) -> int:
                return self.now_ms

        clock = _Clock()
        sleeps: list[float] = []
        throttle: MinIntervalThrottle

        def _sleep(sec: float) -> None:
            sleeps.append(sec)
            clock.now_ms += round(sec * 1000)
            if len(sleeps) == 1:
                throttle.min_interval = 2.0

        throttle = MinIntervalThrottle(0.5, clock=clock, sleep=_sleep)
        throttle.wait()  # t=10.0s
        clock.now_ms += 100  # t=10.1s
        throttle.wait()  # sleeps 0.4s -> raised to 2.0s -> sleeps remaining 1.5s

        assert sleeps == [pytest.approx(0.4), pytest.approx(1.5)]
        assert clock.now_ms == 12_000

    def test_runtime_disable_during_sleep_returns_immediately(self) -> None:
        """Setting min_interval=0.0 during sleep exits immediately without 1ms sleep."""
        from pyrate_limiter import AbstractClock

        class _Clock(AbstractClock):
            def __init__(self) -> None:
                self.now_ms = 10_000

            def now(self) -> int:
                return self.now_ms

        clock = _Clock()
        sleeps: list[float] = []
        throttle: MinIntervalThrottle

        def _sleep(sec: float) -> None:
            sleeps.append(sec)
            throttle.min_interval = 0.0

        throttle = MinIntervalThrottle(0.5, clock=clock, sleep=_sleep)
        throttle.wait()
        throttle.wait()
        assert sleeps == [pytest.approx(0.5)]


class TestThreadSafety:
    """#658 批次4a correctness F2：多线程共享实例时间隔契约保持."""

    def test_concurrent_wait_keeps_interval(self) -> None:
        """8 线程×3 次并发 wait：真实 MinIntervalThrottle 相邻起点间隔不塌缩."""
        import itertools
        import threading
        from concurrent.futures import ThreadPoolExecutor

        min_interval = 0.015
        starts: list[float] = []
        starts_lock = threading.Lock()
        throttle = MinIntervalThrottle(min_interval)
        barrier = threading.Barrier(8)

        def worker() -> None:
            barrier.wait()
            for _ in range(3):
                throttle.wait()
                with starts_lock:
                    assert throttle._last_request_monotonic is not None
                    starts.append(throttle._last_request_monotonic)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker) for _ in range(8)]
            for future in futures:
                future.result()
        starts.sort()
        assert len(starts) == 24
        gaps = [b - a for a, b in itertools.pairwise(starts)]
        assert min(gaps) >= min_interval * 0.75, (
            f"concurrent wait broke interval contract: min gap={min(gaps)}"
        )
