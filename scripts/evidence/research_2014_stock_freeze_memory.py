"""Full-market decade freeze benchmark against the real retained root (local-002).

以正式冻结车道（``FrozenHistoryProvider`` + 真实 ``SnapshotReadService`` +
roster 成员解析，参照 ``BacktestRuntimeBuilder._build_data_feed`` 的调用形态）
对真实 state root 执行全市场 × 十年窗冻结，度量峰值 RSS（进程高水位
ru_maxrss）与各阶段耗时；同代码对 13 成员 ETF 池跑秒级对照车道。冻结完成后
对落盘句柄抽查 ``get_bars`` 证明可查。Usage::

    DITTO_CONFIG_ROOT=... DITTO_STATE_ROOT=... DITTO_CACHE_ROOT=... \\
        uv run --no-sync python scripts/evidence/research_2014_stock_freeze_memory.py \\
        --universe csi_a_share --asset-class stock --control

隔离约定同 research_2014_etf_dividend_backfill.py：state root 指真实根，
cache/scratch 隔离在 worktree .cache/ 下，不动真实根内容。
"""

from __future__ import annotations

import argparse
import resource
import sys
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

import orjson
import polars as pl
from ditto_application.builders.frozen_history import FrozenHistoryProvider
from ditto_application.builders.historical_members import (
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_application.exceptions import AppBuilderError
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.provider import BarQuery
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.identity import InstrumentId

_CALENDAR_TAIL_DAYS = 31
_WARMUP_DAYS = 5
_KNOWLEDGE_LAG_DAYS = 1


class _Container(Protocol):
    """The two frozen-lane dependencies this benchmark resolves from the container."""

    def get(self, key: type, /) -> object: ...


def _peak_rss_bytes() -> int:
    """进程高水位 RSS（字节）；macOS ru_maxrss 单位是字节，Linux 是 KB."""
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return raw if sys.platform == "darwin" else raw * 1024


def _roster_id_map(roster: Iterator[Mapping[str, object]]) -> dict[str, InstrumentId]:
    return {
        str(row["source_ticker"]): InstrumentId(int(str(row["instrument_id"])))
        for row in roster
    }


def _freeze_lane(
    container: _Container,
    *,
    universe: str,
    asset_class: str,
    start: str,
    end: str,
    scratch_root: Path,
    include_fundamentals: bool,
) -> dict[str, object]:
    """Run one full freeze lane the way the backtest runtime builder does."""
    metadata = container.get(MetadataService)
    assert isinstance(metadata, MetadataService)
    reader = container.get(SnapshotReadService)
    assert isinstance(reader, SnapshotReadService)
    provider = FrozenHistoryProvider(
        reader, frozen_at=datetime.now(UTC), scratch_root=scratch_root
    )
    provider.membership_intervals = freeze_membership_intervals(
        metadata, universe, start=start, end=end
    )
    provider.roster.extend(
        freeze_roster(
            metadata, provider.membership_intervals, start=start, source="tushare"
        )
    )
    id_map = _roster_id_map(iter(provider.roster))
    provider.members = tuple(id_map)
    provider.instrument_ids = tuple(int(iid) for iid in id_map.values())
    calendar_end = (
        date.fromisoformat(end) + timedelta(days=_CALENDAR_TAIL_DAYS)
    ).isoformat()
    started = time.monotonic()
    marks: list[tuple[str, float]] = []
    data_start = provider.prepare_calendar(
        start=start,
        end=calendar_end,
        warmup=_WARMUP_DAYS,
        lag=_KNOWLEDGE_LAG_DAYS,
    )
    marks.append(("calendar", time.monotonic() - started))
    provider.freeze(
        ticker_ids=id_map,
        asset_class=asset_class,
        start=data_start,
        end=end,
        calendar_end=calendar_end,
        include_fundamentals=include_fundamentals,
    )
    marks.append(("freeze_grid_datasets", time.monotonic() - started))
    dividends_error: str | None = None
    try:
        provider.freeze_cash_dividends(start=start, end=end)
    except AppBuilderError as exc:
        # 股票池 dividend 申报史的完整覆盖是数据缺证门（与票 767 ETF 首请求
        # 同族）；如实记录结构化错误，grid 冻结证据继续收集。
        dividends_error = str(exc)
    marks.append(("dividends", time.monotonic() - started))
    sampled = []
    for ticker in sorted(id_map)[:5]:
        query_start = (date.fromisoformat(end) - timedelta(days=10)).isoformat()
        bars = provider.get_bars(
            BarQuery(instruments=(ticker,), start=query_start, end=end)
        )
        sampled.append(
            {
                "ticker": ticker,
                "rows": int(bars.height),
                "close_last": _last_close(bars),
            }
        )
    marks.append(("queries", time.monotonic() - started))
    snapshot = {
        "universe": universe,
        "asset_class": asset_class,
        "members": len(id_map),
        "window": f"{start}..{end}",
        "scratch_bytes": sum(
            path.stat().st_size for path in scratch_root.rglob("*") if path.is_file()
        ),
        "peak_rss_bytes": _peak_rss_bytes(),
        "elapsed_s": {key: round(value, 2) for key, value in marks},
        "query_samples": sampled,
        "sources_verified": len(provider.sources),
        "dividends_error": dividends_error,
    }
    provider.release()
    return snapshot


def _last_close(bars: pl.DataFrame) -> float | None:
    if bars.is_empty() or "close" not in bars.columns:
        return None
    value = bars["close"][-1]
    return float(value) if value is not None else None


def main(argv: list[str] | None = None) -> int:
    """Run the requested freeze lanes and report measured envelopes as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe", default="csi_a_share")
    parser.add_argument("--asset-class", choices=["stock", "etf"], default="stock")
    parser.add_argument("--start", default="2014-01-01")
    parser.add_argument("--end", default="2026-11-11")
    parser.add_argument(
        "--scratch",
        type=Path,
        default=Path(".cache/freeze-benchmark") / "freeze-bench",
        help="run-scoped scratch root, explicit location, reclaimed at exit",
    )
    parser.add_argument(
        "--control",
        action="store_true",
        help="also run the 13-member ETF pool control lane (csi_etf_broad)",
    )
    args = parser.parse_args(argv)

    lanes = []
    with make_app_container() as container:
        lanes.append(
            _freeze_lane(
                container,
                universe=args.universe,
                asset_class=args.asset_class,
                start=args.start,
                end=args.end,
                scratch_root=args.scratch,
                include_fundamentals=args.asset_class == "stock",
            )
        )
        if args.control:
            lanes.append(
                _freeze_lane(
                    container,
                    universe="csi_etf_broad",
                    asset_class="etf",
                    start=args.start,
                    end=args.end,
                    scratch_root=args.scratch.parent / "freeze-bench-control",
                    include_fundamentals=False,
                )
            )
    sys.stdout.write(
        orjson.dumps(
            {
                "benchmark": "research_2014_stock_freeze_memory",
                "ticket": "local-002",
                "recorded_at": datetime.now(UTC).isoformat(),
                "lanes": lanes,
            },
            option=orjson.OPT_INDENT_2,
        ).decode()
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
