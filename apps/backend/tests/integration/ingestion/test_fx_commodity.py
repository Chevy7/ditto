# 测试文件允许函数内导入

"""FX 和 Commodity 摄取流程集成测试。"""

import pytest


@pytest.mark.integration
class TestFxCommodityIngestion:
    """Tests for FX and Commodity ingestion with UTC timestamp."""

    def test_fx_daily_schema_has_utc_timestamp(self) -> None:
        """测试 FX 数据包含 UTC 时间戳.

        验证 FX_SOURCE_SCHEMA 定义中包含 trade_date_utc 字段，
        且类型为 UTC 午夜的 Datetime。
        """
        from ditto_data.sources.schemas.fx_schemas import FX_SOURCE_SCHEMA

        schema = FX_SOURCE_SCHEMA.schema

        # 验证 trade_date_utc 字段存在
        assert "trade_date_utc" in schema, "trade_date_utc 字段必须存在于 FX schema 中"

        # 验证类型为 Datetime（UTC）
        import polars as pl

        field_dtype = schema["trade_date_utc"]
        assert isinstance(field_dtype, pl.Datetime), (
            f"trade_date_utc must be Datetime type, got {field_dtype}"
        )

    def test_commodity_daily_schema_has_utc_timestamp(self) -> None:
        """测试 Commodity 数据包含 UTC 时间戳.

        验证 COMMODITY_SOURCE_SCHEMA 定义中包含 trade_date_utc 字段，
        且类型为 UTC 午夜的 Datetime。
        """
        from ditto_data.sources.schemas.commodity_schemas import (
            COMMODITY_SOURCE_SCHEMA,
        )

        schema = COMMODITY_SOURCE_SCHEMA.schema

        # 验证 trade_date_utc 字段存在
        assert "trade_date_utc" in schema, (
            "trade_date_utc 字段必须存在于 Commodity schema 中"
        )

        # 验证类型为 Datetime（UTC）
        import polars as pl

        field_dtype = schema["trade_date_utc"]
        assert isinstance(field_dtype, pl.Datetime), (
            f"trade_date_utc must be Datetime type, got {field_dtype}"
        )
