"""Research catalog API DTOs."""

from __future__ import annotations

from ditto_platform.foundation.json_types import JsonValue
from pydantic import BaseModel, ConfigDict

__all__ = [
    "FactorDescriptorResponse",
]


class FactorDescriptorResponse(BaseModel):
    """API view of one governed core-factor descriptor."""

    factor_id: str
    resolved_payload: dict[str, JsonValue]

    model_config = ConfigDict(strict=True, extra="ignore")
