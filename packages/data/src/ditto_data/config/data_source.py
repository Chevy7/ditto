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
    fetch_lanes: int = Field(default=2, ge=1, le=8)
    rate_limit_global_rate: int | None = Field(default=None)
    rate_limit_daily_rate: int | None = Field(default=None)
    rate_limit_daily_quota: int | None = Field(default=None)

    # API 凭据（由环境变量或 keyring 注入，严禁硬编码）
    tushare_token: str = Field(default="")
    fred_api_key: str = Field(default="")
    fuyao_api_key: str = Field(default="")
    twelvedata_api_key: str = Field(default="")
    fuyao_base_url: str = Field(default="https://fuyao.aicubes.cn")

    # 日内微观数据源配置（eltdx 7709 免费行情 + 腾讯 ifzq 应急降级，均具安全默认值）
    eltdx_enabled: bool = Field(default=True)
    eltdx_hosts: tuple[str, ...] = Field(default=())
    eltdx_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    eltdx_pool_size: int = Field(default=2, ge=1, le=16)
    eltdx_circuit_breaker_threshold: int = Field(default=3, ge=1, le=20)
    eltdx_circuit_breaker_cooldown_seconds: float = Field(
        default=60.0, ge=1.0, le=3600.0
    )
    tencent_intraday_fallback_enabled: bool = Field(default=True)
    tencent_ifzq_base_url: str = Field(default="https://ifzq.gtimg.cn")
    tencent_ifzq_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
