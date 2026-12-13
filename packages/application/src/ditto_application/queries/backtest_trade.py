"""BacktestTrade query facade — 从回测产物读取成交明细."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import orjson
import polars as pl
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.artifact_evidence import (
    ArtifactFileLayout,
    backtest_report_source,
    resolve_artifact,
)
from ditto_application.queries.artifact_utils import find_artifact

__all__ = ["BacktestTradeQueryFacade", "TradeRecord"]

_TRADE_LOG_FILENAME = "trade_log.parquet"
_REPORT_FILENAME = "backtest_report.json"


@dataclass(frozen=True)
class TradeRecord:
    """回测成交记录 — 对应 trade_log.parquet 的行结构与可选逐项费用明细."""

    trade_date: str
    instrument_id: int
    direction: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    quantity: int
    pnl: float
    symbol: str | None = None
    commission: float | None = None
    stamp_duty: float | None = None
    transfer_fee: float | None = None
    slippage: float | None = None
    total_fee: float | None = None


def _df_to_trade_records(df: pl.DataFrame) -> list[TradeRecord]:
    """将 DataFrame 转换为 TradeRecord 列表."""
    if df.is_empty():
        return []
    trade_date_column = "trade_date" if "trade_date" in df.columns else "exit_date"
    pnl_column = "pnl" if "pnl" in df.columns else "net_pnl"
    rows = df.to_dicts()
    return [
        TradeRecord(
            trade_date=str(row[trade_date_column]),
            instrument_id=int(row["instrument_id"]),
            direction=str(row["direction"]),
            entry_date=str(row["entry_date"]),
            exit_date=str(row["exit_date"]),
            entry_price=float(row["entry_price"]),
            exit_price=float(row["exit_price"]),
            quantity=int(row["quantity"]),
            pnl=float(row[pnl_column]),
        )
        for row in rows
    ]


def _as_float(value: object) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0


def _read_report_fills(
    record: StrategyArtifactRecord,
) -> list[dict[str, object]] | None:
    report_src = backtest_report_source(record, _REPORT_FILENAME)
    if report_src is None:
        return None
    try:
        raw_bytes = (
            report_src
            if isinstance(report_src, bytes)
            else Path(report_src).read_bytes()
        )
        payload_obj: object = orjson.loads(raw_bytes)
    except (OSError, ValueError):
        return None
    if not isinstance(payload_obj, dict):
        return None
    fee_stmt_obj = cast(dict[str, object], payload_obj).get("fee_statement")
    if not isinstance(fee_stmt_obj, dict):
        return None
    fills_obj = cast(dict[str, object], fee_stmt_obj).get("fills")
    if not isinstance(fills_obj, list):
        return None
    return [
        cast(dict[str, object], item)
        for item in cast(list[object], fills_obj)
        if isinstance(item, dict)
    ]


class BacktestTradeQueryFacade:
    """
    回测成交查询 facade.

    封装 StrategyArtifactService，根据 run_id 查找产物目录，
    读取 trade_log.parquet 并返回结构化 DataFrame.
    """

    def __init__(
        self,
        artifact_service: StrategyArtifactService,
        evidence_layout: ArtifactFileLayout | None = None,
    ) -> None:
        self._service = artifact_service
        self._evidence_layout = evidence_layout

    def query_trades(
        self,
        *,
        run_id: str,
        start_date: str | None = None,
        end_date: str | None = None,
        trade_date: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[TradeRecord]:
        """
        查询回测成交明细.

        Args:
            run_id: 回测运行 ID
            start_date: 过滤起始日期 (YYYY-MM-DD)，过滤 exit_date < start_date 的记录
            end_date: 过滤截止日期 (YYYY-MM-DD)，过滤 entry_date > end_date 的记录
            trade_date: 精确单日筛选 (YYYY-MM-DD)，优先返回含逐项费用的当日成交流水
            limit: 返回数量限制
            offset: 跳过前 N 条记录

        Returns:
            TradeRecord 列表，找不到时返回空列表

        """
        record = resolve_artifact(
            find_artifact(self._service, run_id, ArtifactKind.BACKTEST_REPORT),
            self._evidence_layout,
        )
        if record is None:
            return []

        if trade_date is not None:
            day_fills = self._load_day_fee_bills(record, trade_date=trade_date)
            if day_fills is not None:
                sliced = day_fills[offset:] if offset > 0 else day_fills
                return sliced[:limit] if limit is not None else sliced

        source = backtest_report_source(record, _TRADE_LOG_FILENAME)
        if source is None or (isinstance(source, str) and not Path(source).exists()):
            return []

        df = pl.read_parquet(source)
        df = self._filter_closed_trades(df)
        if trade_date is not None:
            date_col = "trade_date" if "trade_date" in df.columns else "exit_date"
            df = df.filter(
                (pl.col(date_col) == trade_date)
                | (pl.col("entry_date") == trade_date)
                | (pl.col("exit_date") == trade_date)
            )
        else:
            df = self._apply_date_filters(df, start_date, end_date)
        df = self._apply_pagination(df, limit, offset)
        return _df_to_trade_records(df)

    @staticmethod
    def _load_day_fee_bills(
        record: StrategyArtifactRecord,
        *,
        trade_date: str,
    ) -> list[TradeRecord] | None:
        """Read exact per-fill itemized fees on ``trade_date`` from report JSON."""
        fills = _read_report_fills(record)
        if fills is None:
            return None
        matched: list[TradeRecord] = []
        for fill in fills:
            if str(fill.get("trade_date", "")) != trade_date:
                continue
            price = _as_float(fill.get("price"))
            raw_symbol = fill.get("symbol")
            matched.append(
                TradeRecord(
                    trade_date=trade_date,
                    instrument_id=_as_int(fill.get("instrument_id")),
                    direction=str(fill.get("direction", "")),
                    entry_date=trade_date,
                    exit_date=trade_date,
                    entry_price=price,
                    exit_price=price,
                    quantity=_as_int(fill.get("quantity")),
                    pnl=0.0,
                    symbol=str(raw_symbol) if raw_symbol else None,
                    commission=_as_float(fill.get("commission")),
                    stamp_duty=_as_float(fill.get("stamp_duty")),
                    transfer_fee=_as_float(fill.get("transfer_fee")),
                    slippage=_as_float(fill.get("slippage")),
                    total_fee=_as_float(fill.get("total_fee")),
                )
            )
        return matched

    @staticmethod
    def _filter_closed_trades(df: pl.DataFrame) -> pl.DataFrame:
        """Exclude current-engine aggregate rows that still represent open positions."""
        pnl_column = "pnl" if "pnl" in df.columns else "net_pnl"
        return df.drop_nulls(["exit_date", "exit_price", pnl_column])

    @staticmethod
    def _apply_date_filters(
        df: pl.DataFrame,
        start_date: str | None,
        end_date: str | None,
    ) -> pl.DataFrame:
        """应用日期范围过滤."""
        if start_date is not None:
            df = df.filter(pl.col("exit_date") >= start_date)
        if end_date is not None:
            df = df.filter(pl.col("entry_date") <= end_date)
        return df

    @staticmethod
    def _apply_pagination(
        df: pl.DataFrame,
        limit: int | None,
        offset: int,
    ) -> pl.DataFrame:
        """应用分页."""
        if offset > 0:
            df = df.slice(offset)
        if limit is not None:
            df = df.head(limit)
        return df
