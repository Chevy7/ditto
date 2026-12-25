"""Common enumerations and data structures for Data."""

from __future__ import annotations

from enum import Enum, StrEnum
from typing import Literal, NamedTuple

# 资产类别类型别名
type AssetClassType = Literal[
    "stock", "etf", "index", "fx", "commodity", "bond", "futures", "option"
]

__all__ = [
    "AssetClassType",
    "DateScheduleType",
    "Domain",
    "InstrumentIdRange",
    "Source",
]


# ============ 日期调度类型枚举 ============
class DateScheduleType(Enum):
    """
    数据集日期调度类型.

    用于确定数据摄取时的日期序列生成策略。

    Attributes:
        TRADING_DAYS: A 股交易日驱动（stock_daily, etf_daily 等）
        NATURAL_DAYS: 自然日驱动（fx_daily 等）
        SOURCE_DEFINED: 由数据源决定（commodity_daily, macro_indicators）

    """

    TRADING_DAYS = "trading_days"
    NATURAL_DAYS = "natural_days"
    SOURCE_DEFINED = "source_defined"


# ============ Domain 枚举 ============
class Domain(StrEnum):
    """
    支持的数据域类型。

    数据域枚举，用于 App 层 IngestionCoordinator 路由和域级别数据管理。
    """

    METADATA = "metadata"
    MARKET = "market"
    CAPITAL = "capital"
    FUNDAMENTAL = "fundamental"
    MACRO = "macro"


# ============ Source 枚举 ============
class Source(StrEnum):
    """
    支持的数据源类型。

    数据源枚举，统一管理所有外部数据源。
    """

    TUSHARE = "tushare"
    AKSHARE = "akshare"  # 预留，未来支持
    FRED = "fred"  # Federal Reserve Economic Data (美国宏观数据)
    FUYAO = "fuyao"  # 同花顺开源金融数据（冗余源）
    CONFIG = "config"  # 维护者确认的本地声明配置（ETF 参考事实，#408）


_RANGES: dict[AssetClassType, tuple[int, int]] = {
    "stock": (1_000_000, 1_999_999),
    "etf": (2_000_000, 2_999_999),
    "index": (3_000_000, 3_999_999),
    "fx": (4_000_000, 4_999_999),
    "commodity": (5_000_000, 5_999_999),
    "bond": (6_000_000, 6_999_999),
    "futures": (7_000_000, 7_999_999),
    "option": (8_000_000, 8_999_999),
}


class InstrumentIdRange(NamedTuple):
    """
    Instrument ID range definition.

    统一使用百万级范围:
    - stock: 1M (1,000,000 - 1,999,999)
    - etf: 2M (2,000,000 - 2,999,999)
    - index: 3M (3,000,000 - 3,999,999)
    - fx: 4M (4,000,000 - 4,999,999)
    - commodity: 5M (5,000,000 - 5,999,999)
    - bond: 6M (6,000,000 - 6,999,999)
    - futures: 7M (7,000,000 - 7,999,999)
    - option: 8M (8,000,000 - 8,999,999)

    避免未来 instrument_id 冲突，并保持范围一致性。

    Provides bidirectional mapping between asset classes and ID ranges:
    - get_range(asset_class): asset_class → (min_id, max_id)
    - detect_asset_class(ids): ids → asset_class
    """

    min_id: int
    max_id: int

    @classmethod
    def get_range(cls, asset_class: str) -> InstrumentIdRange:
        """Get ID range for asset class."""
        if asset_class not in _RANGES:
            raise ValueError(f"Unknown asset class: {asset_class}")

        lo, hi = _RANGES[asset_class]
        return cls(lo, hi)

    @classmethod
    def detect_asset_class(cls, ids: list[int]) -> AssetClassType:
        """
        Detect asset class from a list of IDs.

        Args:
            ids: List of instrument IDs.

        Returns:
            Asset class string.

        Raises:
            ValueError: If mixed asset classes detected, empty list,
                or unrecognized IDs.

        Examples:
            >>> InstrumentIdRange.detect_asset_class([1_000_001, 1_000_002])
            'stock'
            >>> InstrumentIdRange.detect_asset_class([4_000_001])
            'fx'

        """
        if not ids:
            raise ValueError("无法推断空 instrument_id 列表的资产类别")

        # 统计各范围命中次数
        hits: dict[AssetClassType, int] = dict.fromkeys(_RANGES, 0)
        unknown_ids: list[int] = []

        for instrument_id in ids:
            matched = False
            for ac, (lo, hi) in _RANGES.items():
                if lo <= instrument_id <= hi:
                    hits[ac] += 1
                    matched = True
                    break
            if not matched:
                unknown_ids.append(instrument_id)

        # 存在未知范围 ID，抛异常
        _MAX_SAMPLE = 5  # 最多显示 5 个未知 ID
        if unknown_ids:
            sample = unknown_ids[:_MAX_SAMPLE]
            suffix = "..." if len(unknown_ids) > _MAX_SAMPLE else ""
            raise ValueError(f"instrument_id {sample}{suffix} 不在任何已定义范围内")

        # 检测命中的资产类别
        detected: list[AssetClassType] = [ac for ac, count in hits.items() if count > 0]

        if len(detected) > 1:
            display_names = {
                "stock": "stock",
                "etf": "ETF",
                "index": "index",
                "fx": "FX",
                "commodity": "commodity",
                "bond": "bond",
                "futures": "futures",
                "option": "option",
            }
            classes = [display_names[c] for c in detected]
            classes_str = ", ".join(classes)
            raise ValueError(
                "检测到混合资产类别查询。ID 包含 "
                + f"{classes_str}。请分别查询每个资产类别。"
            )

        if not detected:
            # 理论上不会到这里，因为 unknown_ids 已经处理了
            raise ValueError("无法确定资产类别")

        return detected[0]
