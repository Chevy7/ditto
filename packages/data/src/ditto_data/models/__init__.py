"""
Data models for data transfer objects.

仅聚合外部消费者实际使用的公共符号。
内部模块应直接引用叶模块，不应从此 barrel 导入。
"""

from ditto_data.models.source_codes import (
    FRED_INDICATOR_CODES,
    GLOBAL_INDEX_CODES,
    METAL_CODE_ALIASES,
)
from ditto_data.models.taxonomy import (
    DateScheduleType,
    Domain,
    InstrumentIdRange,
    Source,
)

__all__ = [
    "FRED_INDICATOR_CODES",
    "GLOBAL_INDEX_CODES",
    "METAL_CODE_ALIASES",
    "DateScheduleType",
    "Domain",
    "InstrumentIdRange",
    "Source",
]
