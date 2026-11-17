"""
冻结窗三轴 pre-flight 探针（票 local-044）.

payload 级复刻引擎 joined 门语义的近似预检（非引擎执行路径）：真跑前的
分钟级数据面扫雷。窗口起点/数据面/门语义任一变更后必须全轴复扫
（docs/engineering/testing.md 成本分层节）。三轴：

1. unknown_status：bars 行无对应 status 行（引擎门=unknown stock status）；
2. invalid_limits：非停牌 bars 行无 limit 行，按 trading_from 分计交易窗/
   lookback（引擎 lookback 容忍语义，票 local-043）；
3. no_anchor：suspended 且当日无 bar 且全库无更早 bar（票 local-041 族）。
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import polars as pl

from ditto_data.services.market_status import effective_list_bound

_KEYS = ["source_ticker", "trade_date"]


def _top_offenders(frame: pl.DataFrame, *, limit: int = 5) -> list[dict[str, object]]:
    if frame.is_empty():
        return []
    rows = (
        frame.group_by("source_ticker")
        .agg(pl.len().alias("cells"), pl.col("trade_date").min().alias("first"))
        .sort("cells", descending=True)
        .head(limit)
    )
    return [
        {
            "ticker": row["source_ticker"],
            "cells": row["cells"],
            "first": row["first"].isoformat(),
        }
        for row in rows.iter_rows(named=True)
    ]


def _drop_pre_listing(
    frame: pl.DataFrame, list_dates: pl.DataFrame | None
) -> tuple[pl.DataFrame, int]:
    """第六层: 上市前行(NEEQ 史)不要求交易所执行事实, 与引擎门同步豁免."""
    if list_dates is None or frame.is_empty():
        return frame, 0
    kept = (
        frame.join(list_dates, on="source_ticker", how="left")
        .filter(
            pl.col("list_date").is_null()
            | (pl.col("trade_date") >= pl.col("list_date"))
        )
        .drop("list_date")
    )
    return kept, frame.height - kept.height


def preflight_axes(
    bars: pl.DataFrame,
    status: pl.DataFrame,
    limits: pl.DataFrame,
    first_bars: pl.DataFrame,
    *,
    trading_from: str | None = None,
    list_dates: pl.DataFrame | None = None,
    status_coverage: dict[str, str] | None = None,
) -> dict[str, dict[str, object]]:
    """三轴计数与 top 定位样例；输入帧非空由 run_preflight 断言。"""
    bars_u = bars.select(_KEYS).unique(_KEYS)
    status_u = status.select(_KEYS).unique(_KEYS)
    limits_u = limits.select(_KEYS).unique(_KEYS)

    unknown_raw = bars_u.join(status_u, on=_KEYS, how="anti")
    unknown, exempt_unknown = _drop_pre_listing(unknown_raw, list_dates)
    synthesized = 0
    if status_coverage and not unknown.is_empty():
        # 票 local-043 第七层：清单内 coverage_from 前的格由引擎按「有 bar
        # ⇒非停牌」合成——与 unknown 同判为非阻断，单列 synthesized 计数。
        coverage_frame = pl.DataFrame(
            {
                "source_ticker": list(status_coverage),
                "coverage_from": [
                    date.fromisoformat(d) for d in status_coverage.values()
                ],
            }
        )
        synthesized = (
            unknown.join(coverage_frame, on="source_ticker", how="semi")
            .join(coverage_frame, on="source_ticker", how="left")
            .filter(pl.col("trade_date") < pl.col("coverage_from"))
            .height
        )
        unknown = (
            unknown.join(coverage_frame, on="source_ticker", how="left")
            .filter(
                pl.col("coverage_from").is_null()
                | (pl.col("trade_date") >= pl.col("coverage_from"))
            )
            .drop("coverage_from")
        )

    non_suspended = status.filter(~pl.col("is_suspended")).select(_KEYS).unique(_KEYS)
    invalid_raw = bars_u.join(non_suspended, on=_KEYS, how="semi").join(
        limits_u, on=_KEYS, how="anti"
    )
    invalid, exempt_invalid = _drop_pre_listing(invalid_raw, list_dates)
    if trading_from is not None:
        trading_mask = pl.col("trade_date") >= date.fromisoformat(trading_from)
        trading_cells = invalid.filter(trading_mask).height
    else:
        trading_cells = invalid.height

    suspended = status.filter(pl.col("is_suspended")).select(_KEYS).unique(_KEYS)
    no_anchor_raw = (
        suspended.join(bars_u, on=_KEYS, how="anti")
        .join(first_bars, on="source_ticker", how="left")
        .filter(
            pl.col("first_bar").is_null()
            | (pl.col("first_bar") >= pl.col("trade_date"))
        )
    )
    no_anchor, exempt_anchor = _drop_pre_listing(no_anchor_raw, list_dates)
    return {
        "axis_unknown_status": {
            "cells": unknown.height,
            "tickers": unknown["source_ticker"].n_unique(),
            "pre_listing_exempt": exempt_unknown,
            "synthesized": synthesized,
            "top": _top_offenders(unknown),
        },
        "axis_invalid_limits": {
            "trading_cells": trading_cells,
            "lookback_cells": invalid.height - trading_cells,
            "tickers": invalid["source_ticker"].n_unique(),
            "pre_listing_exempt": exempt_invalid,
            "top": _top_offenders(invalid),
        },
        "axis_no_anchor": {
            "cells": no_anchor.height,
            "tickers": no_anchor["source_ticker"].n_unique(),
            "pre_listing_exempt": exempt_anchor,
            "top": _top_offenders(no_anchor),
        },
    }


def run_preflight(
    state_root: Path,
    start: str,
    end: str,
    *,
    trading_from: str | None = None,
    status_coverage: dict[str, str] | None = None,
) -> dict[str, object]:
    """只读装配真实根 payload 帧并跑三轴；任一输入帧为空即失败（防空洞结论）。"""
    meta = state_root / "metadata" / "metadata.sqlite"
    connection = sqlite3.connect(f"file:{meta}?mode=ro", uri=True)
    try:

        def payloads(dataset: str, *, window: bool) -> pl.DataFrame:
            sql = (
                "SELECT payload_uri FROM provider_snapshots "
                "WHERE dataset_id=? AND payload_retained=1"
            )
            params: list[object] = [dataset]
            if window:
                sql += " AND request_start <= ? AND request_end >= ?"
                params += [end, start]
            uris = [row[0] for row in connection.execute(sql, params)]
            if window and not uris:
                raise ValueError(
                    f"no retained {dataset} snapshots {start}..{end}; vacuous guard"
                )
            row_window = (
                (pl.col("trade_date") >= date.fromisoformat(start))
                & (pl.col("trade_date") <= date.fromisoformat(end))
                if window
                else pl.lit(True)
            )
            frames = [
                pl.read_parquet(state_root / uri).filter(row_window) for uri in uris
            ]
            return pl.concat(frames) if frames else pl.DataFrame()

        # 票 local-043 C2：迁码别名折叠——旧码行并到现码后再做三轴
        # （与引擎 instrument 键语义对齐，否则迁码族永远假红）。
        aliases = {
            str(old_code): str(new_code)
            for old_code, new_code in connection.execute(
                """SELECT a.source_ticker, p.source_ticker
                   FROM instrument_mapping a
                   JOIN instrument_mapping p
                     ON p.instrument_id = a.instrument_id AND p.source = a.source
                   WHERE a.source = 'tushare' AND a.is_primary = 0
                     AND p.is_primary = 1
                     AND NOT EXISTS (
                       SELECT 1 FROM instrument_mapping q
                       WHERE q.source = a.source
                         AND q.source_ticker = p.source_ticker
                         AND q.is_primary = 1
                         AND q.instrument_id != a.instrument_id
                     )"""
            )
        }

        def _collapse(frame: pl.DataFrame, *extra: str) -> pl.DataFrame:
            if not aliases or frame.is_empty():
                return frame
            return frame.with_columns(
                pl.col("source_ticker").str.replace_many(aliases)
            ).unique(subset=[*_KEYS, *extra])

        status = _collapse(
            payloads("stock_status", window=True).select(
                _KEYS[0], _KEYS[1], "is_suspended"
            ),
            "is_suspended",
        )
        limits = _collapse(payloads("stock_limit", window=True).select(_KEYS))
        bars = _collapse(payloads("stock_daily", window=True).select(_KEYS))
        empty = [
            name
            for name, frame in (
                ("stock_daily", bars),
                ("stock_status", status),
                ("stock_limit", limits),
            )
            if frame.is_empty()
        ]
        if empty:
            raise ValueError(
                f"empty payloads {empty} in {start}..{end}; vacuous-green guard"
            )
        first_bars = (
            _collapse(payloads("stock_daily", window=False).select(_KEYS))
            .group_by("source_ticker")
            .agg(pl.col("trade_date").min().alias("first_bar"))
        )
        suffix = {"SZSE": ".SZ", "SSE": ".SH", "BSE": ".BJ"}
        list_dates = pl.DataFrame(
            [
                {
                    "source_ticker": ticker + suffix.get(exchange, ""),
                    "list_date": effective_list_bound(str(listed), exchange),
                }
                for ticker, exchange, listed in connection.execute(
                    """SELECT ticker, exchange, list_date FROM instrument
                       WHERE list_date IS NOT NULL"""
                )
            ],
            schema={"source_ticker": pl.String, "list_date": pl.String},
        ).with_columns(pl.col("list_date").str.to_date())
    finally:
        connection.close()
    axes = preflight_axes(
        bars,
        status,
        limits,
        first_bars,
        trading_from=trading_from,
        list_dates=list_dates if list_dates.height else None,
        status_coverage=status_coverage,
    )
    return {
        "window": {"start": start, "end": end, "trading_from": trading_from},
        "input_rows": {
            "stock_daily": bars.height,
            "stock_status": status.height,
            "stock_limit": limits.height,
        },
        **axes,
    }
