"""Source, coverage and publication state for sovereign yields."""

from typing import Literal

from ditto_application.queries.market_yields import YieldEvidence
from pydantic import BaseModel, ConfigDict, Field


class YieldEvidenceResponse(BaseModel):
    """PIT sample bounds with current source health."""

    model_config = ConfigDict(strict=True, frozen=True)

    source: Literal[
        "rate_cn_yield_daily",
        "rate_us_yield_daily",
        "macro_cn_indicator_vintages",
        "macro_us_indicator_vintages",
    ]
    first_date: str | None
    last_date: str | None
    observation_count: int = Field(ge=0)
    status: (
        Literal[
            "ready", "degraded", "empty_suspect", "failed", "optional_skip", "pending"
        ]
        | None
    )
    generation_id: int | None = Field(ge=0)

    @classmethod
    def from_view(
        cls, evidence: YieldEvidence | None
    ) -> "YieldEvidenceResponse | None":
        if evidence is None:
            return None
        return cls(
            source=evidence.source,
            first_date=evidence.first_date.isoformat() if evidence.first_date else None,
            last_date=evidence.last_date.isoformat() if evidence.last_date else None,
            observation_count=evidence.observation_count,
            status=evidence.status,
            generation_id=evidence.generation_id,
        )
