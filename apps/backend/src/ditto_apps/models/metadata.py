"""
Metadata 域 API 模型.

包含:
- InstrumentQuery: 查询参数模型
- Instrument: 响应模型
- to_instrument: 转换函数
- to_instrument_list: 批量转换函数
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import polars as pl
from ditto_kernel.identity import InstrumentId
from ditto_kernel.instrument import AssetClass
from ditto_kernel.microstructure import resolve_instrument_microstructure
from ditto_kernel.query_clock import QueryPhase
from pydantic import BaseModel, ConfigDict, Field, model_validator


class InstrumentQuery(BaseModel):
    """
    标的查询参数模型.

    Attributes:
        asset_class: 资产类别过滤 (可选)
        exchange: 交易所过滤 (可选)
        is_active: 活跃状态过滤 (可选)
        limit: 返回数量限制, 默认 100, 范围 1-1000

    """

    asset_class: AssetClass | None = Field(default=None, description="资产类别过滤")
    exchange: str | None = Field(default=None, description="交易所过滤")
    is_active: bool | None = Field(default=None, description="活跃状态过滤")
    limit: int = Field(default=100, ge=1, le=1000, description="返回数量限制")

    model_config = ConfigDict(
        strict=True,
        extra="ignore",
    )


class Instrument(BaseModel):
    """
    标的响应模型.

    Attributes:
        instrument_id: 标的 ID
        ticker: 裸代码 (如 600000)
        name: 证券名称
        asset_class: 资产类别
        exchange: 交易所代码
        list_date: 上市日期 (可选)
        is_active: 是否活跃

    """

    instrument_id: InstrumentId = Field(description="标的 ID")
    ticker: str = Field(description="裸代码")
    name: str = Field(description="证券名称")
    asset_class: AssetClass = Field(description="资产类别")
    exchange: str = Field(description="交易所代码")
    list_date: str | None = Field(default=None, description="上市日期")
    is_active: bool = Field(description="是否活跃")
    price_increment: Decimal = Field(
        default=Decimal("0.01"),
        description="最小变动价位 (如股票 0.01, ETF 0.001)",
    )

    model_config = ConfigDict(
        strict=True,
        extra="ignore",
    )


class InstrumentCatalogSummaryResponse(BaseModel):
    """Server-side full-catalog instrument totals grouped by exchange."""

    model_config = ConfigDict(strict=True)

    total: int = Field(ge=0, description="匹配过滤条件的标的总数")
    exchange_counts: dict[str, int] = Field(
        default_factory=dict, description="按交易所分组的精确服务端计数"
    )


class IndustryClassificationResponse(BaseModel):
    """An industry classification and its parent, if recorded."""

    industry_id: str
    industry_name: str
    industry_level: str
    parent_id: str | None
    source: str | None
    is_active: int


class ETFFieldResponse(BaseModel):
    """One ETF comparison field and its source and availability."""

    value: str | float | None
    unit: str | None
    observed_on: str | None
    published_at: str | None
    source: str | None
    source_snapshot_id: str | None
    eligibility: str | None
    missing_reason: str | None
    eligibility_reasons: tuple[str, ...] = ()
    sample_count: int | None = None
    effective_from: str | None = None
    effective_to: str | None = None


class ETFCandidateQueryParams(BaseModel):
    """Explicit temporal and comparison inputs for ETF candidates."""

    as_of_date: date
    phase: QueryPhase = "POST_CLOSE"
    cutoff: datetime | None = None
    source_snapshot_id: str
    exposure: str | None = None
    asset_exposure: str | None = None
    search: str | None = None
    sort_field: str = "ticker"


class ETFCandidateResponse(BaseModel):
    """One ETF entity with exact-snapshot comparison evidence."""

    instrument_id: int
    ticker: str
    name: str
    exchange: str
    is_active: bool
    fields: dict[str, ETFFieldResponse]
    tracking: ETFTrackingResponse | None = None


class ETFTrackingResponse(BaseModel):
    """PIT-bound NAV versus benchmark total-return evaluation."""

    status: str
    reason: str | None
    tracking_deviation_rate: float | None = None
    tracking_error_rate: float | None = None
    sample_count: int
    start_date: str | None = None
    end_date: str | None = None
    currency: str | None = None
    benchmark_code: str | None = None
    source_snapshot_id: str | None = None
    calendar_snapshot_ids: list[str]
    method: str

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        if isinstance(data, Mapping):
            payload = dict(data)
        elif hasattr(data, "status") and hasattr(data, "method"):
            payload = {
                "status": data.status,
                "reason": getattr(data, "reason", None),
                "tracking_deviation_rate": getattr(
                    data, "tracking_deviation_rate", None
                ),
                "tracking_error_rate": getattr(data, "tracking_error_rate", None),
                "sample_count": getattr(data, "sample_count", None),
                "start_date": getattr(data, "start_date", getattr(data, "start", None)),
                "end_date": getattr(data, "end_date", getattr(data, "end", None)),
                "currency": getattr(data, "currency", None),
                "benchmark_code": getattr(
                    data, "benchmark_code", getattr(data, "benchmark_id", None)
                ),
                "source_snapshot_id": getattr(data, "source_snapshot_id", None),
                "calendar_snapshot_ids": list(
                    getattr(data, "calendar_snapshot_ids", ())
                ),
                "method": data.method,
            }
        else:
            return data
        if "start_date" not in payload and "start" in payload:
            payload["start_date"] = payload.pop("start")
        if "end_date" not in payload and "end" in payload:
            payload["end_date"] = payload.pop("end")
        if "benchmark_code" not in payload and "benchmark_id" in payload:
            payload["benchmark_code"] = payload.pop("benchmark_id")
        return payload


_REF_TO_HTTP_ASSET_CLASS: dict[str, AssetClass] = {
    "stock": AssetClass.STOCK,
    "etf": AssetClass.ETF,
    "index": AssetClass.INDEX,
    "future": AssetClass.FUTURE,
    "futures": AssetClass.FUTURE,
    "bond": AssetClass.BOND,
    "cb": AssetClass.BOND,
    "fund": AssetClass.FUND,
}
_NON_HTTP_REFERENCE_ASSET_CLASSES: frozenset[str] = frozenset(
    {"rate", "repo", "fx", "commodity", "crypto"}
)


def to_instrument(row: dict[str, Any]) -> Instrument:
    """
    将数据库行转换为 Instrument 模型.

    Args:
        row: 数据库行字典，包含 instrument_id, ticker, name, asset_class,
             exchange, list_date, is_active 等字段

    Returns:
        Instrument 模型实例

    """
    # 处理 is_active 字段：数据库中可能存储为 0/1 或 True/False
    is_active_raw = row.get("is_active")
    is_active = bool(is_active_raw) if is_active_raw is not None else True
    raw_asset = str(row["asset_class"]).strip().lower()
    asset_class = _REF_TO_HTTP_ASSET_CLASS.get(raw_asset) or AssetClass(
        row["asset_class"]
    )

    micro = resolve_instrument_microstructure(
        asset_class=raw_asset,
        ticker=str(row["ticker"]),
        exchange=str(row["exchange"]),
    )

    return Instrument(
        instrument_id=InstrumentId(row["instrument_id"]),
        ticker=row["ticker"],
        name=row["name"],
        asset_class=asset_class,
        exchange=row["exchange"],
        list_date=row.get("list_date"),
        is_active=is_active,
        price_increment=micro.price_increment,
    )


def to_instrument_list(df: pl.DataFrame) -> list[Instrument]:
    """
    将 DataFrame 转换为 Instrument 列表.

    Args:
        df: 包含标的数据的 DataFrame

    Returns:
        Instrument 模型实例列表

    """
    if df.is_empty():
        return []

    result: list[Instrument] = []
    for row in df.to_dicts():
        raw_asset = str(row.get("asset_class") or "").strip().lower()
        if raw_asset in _NON_HTTP_REFERENCE_ASSET_CLASSES:
            continue
        result.append(to_instrument(row))

    return result


__all__ = [
    "Instrument",
    "InstrumentCatalogSummaryResponse",
    "InstrumentQuery",
    "to_instrument",
    "to_instrument_list",
]
