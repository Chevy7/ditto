"""数据源配置模型 (Data Layer v2)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["DataSourceSettings"]


class DataSourceSettings(BaseModel):
    """数据源配置（Tushare / FRED / 中债登 / Fuyao 应急切源）."""

    model_config = ConfigDict(extra="ignore")

    # HTTP 配置
    http_base_url: str = Field(default="http://api.tushare.pro")
    tushare_license_reference: str | None = Field(
        default=None,
        description="Source terms or entitlement reference; None means not recorded",
    )
    http_timeout: float = Field(default=30.0, ge=1.0, le=300.0)

    # 重试配置
    retry_max_attempts: int = Field(default=3, ge=1, le=10)
    retry_multiplier: float = Field(default=1.0, ge=0.1)
    retry_min_wait: float = Field(default=1.0, ge=0.1)
    retry_max_wait: float = Field(default=10.0, ge=1.0)

    # 限流配置
    rate_limit_profile: str = Field(default="free")
    rate_limit_global_rate: int | None = Field(default=None)
    rate_limit_daily_rate: int | None = Field(default=None)
    rate_limit_daily_quota: int | None = Field(default=None)

    # API 凭据（由环境变量或 keyring 注入，严禁硬编码）
    tushare_token: str = Field(default="")
    fred_api_key: str = Field(default="")
    fuyao_api_key: str = Field(default="")
    fuyao_base_url: str = Field(default="https://fuyao.aicubes.cn")
