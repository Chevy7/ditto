"""策略 API 模型."""

from __future__ import annotations

from ditto_platform.foundation.json_types import JsonValue
from pydantic import BaseModel, ConfigDict, Field


class CreateStrategyRequest(BaseModel):
    """创建策略请求."""

    strategy_id: str = Field(description="策略 ID")
    name: str = Field(description="策略名称")
    spec_json: dict[str, JsonValue] = Field(description="策略定义 JSON")
    tags: list[str] = Field(default_factory=list, description="标签")

    model_config = ConfigDict(strict=True, extra="ignore")


class UpdateStrategyRequest(BaseModel):
    """更新策略请求."""

    name: str = Field(description="策略名称")
    spec_json: dict[str, JsonValue] = Field(description="策略定义 JSON")
    tags: list[str] = Field(default_factory=list, description="标签")
    version: int | None = Field(default=None, description="版本号(乐观锁)")

    model_config = ConfigDict(strict=True, extra="ignore")


class StrategyResponse(BaseModel):
    """策略响应."""

    strategy_id: str
    name: str
    spec_json: dict[str, JsonValue]
    version: int
    status: str
    created_at: str = ""
    tags: list[str] = []

    model_config = ConfigDict(strict=True, extra="ignore")


class StrategyVersionResponse(BaseModel):
    """One immutable strategy version (list-versions view, no payload bytes)."""

    strategy_id: str
    version: int
    parent_version: int | None
    spec_hash: str
    state: str
    review_outcome: str
    created_at: str
    experiment_id: str | None = None

    model_config = ConfigDict(strict=True, extra="ignore")


class StrategyVersionDetailResponse(BaseModel):
    """One immutable canonical strategy payload and catalog state."""

    strategy_id: str
    version: int
    canonical_spec: dict[str, JsonValue]
    spec_hash: str
    parent_version: int | None
    state: str
    review_outcome: str
    created_at: str

    model_config = ConfigDict(strict=True, extra="forbid")


class StrategyActiveResponse(BaseModel):
    """Active pointer joined with its published payload (get-active view)."""

    strategy_id: str
    active_version: int
    pointer_revision: int
    spec: StrategyResponse

    model_config = ConfigDict(strict=True, extra="ignore")


class StrategySpecValidateRequest(BaseModel):
    """Pre-save candidate spec validation request."""

    spec_json: dict[str, JsonValue] = Field(description="candidate 策略定义 JSON")

    model_config = ConfigDict(strict=True, extra="ignore")


class StrategySpecValidationResponse(BaseModel):
    """Canonical hash + validity + change-detection result for a candidate spec."""

    strategy_id: str
    version: int
    canonical_hash: str
    base_spec_hash: str
    changed: bool
    valid: bool
    errors: list[str] = []

    model_config = ConfigDict(strict=True, extra="ignore")


class SpecChangeResponse(BaseModel):
    """One field-level change between two canonical spec payloads."""

    path: str
    op: str
    old: JsonValue = None
    new: JsonValue = None

    model_config = ConfigDict(strict=True, extra="ignore")


class StrategyVersionDiffResponse(BaseModel):
    """Field-level canonical spec diff of one version against its parent."""

    strategy_id: str
    version: int
    parent_version: int | None
    base_spec_hash: str
    target_spec_hash: str
    changed: bool
    changes: list[SpecChangeResponse] = []

    model_config = ConfigDict(strict=True, extra="ignore")


__all__ = [
    "CreateStrategyRequest",
    "SpecChangeResponse",
    "StrategyActiveResponse",
    "StrategyResponse",
    "StrategySpecValidateRequest",
    "StrategySpecValidationResponse",
    "StrategyVersionDetailResponse",
    "StrategyVersionDiffResponse",
    "StrategyVersionResponse",
    "UpdateStrategyRequest",
]
