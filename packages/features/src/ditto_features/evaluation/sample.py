"""Evidence for the actual security-session sample and gross forward returns."""

from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class FactorEvaluationSample(BaseModel):
    """Sample and label source verified against an immutable publication."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_class: Literal["stock", "etf"]
    scope_key: str = Field(min_length=1)
    source: str = Field(min_length=1)
    source_observations: tuple[str, ...] = Field(min_length=1)
    knowledge_cutoff: AwareDatetime
    sample_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    instrument_count: int = Field(ge=1)
    candidate_count: int = Field(ge=1)
    valid_value_count: int = Field(ge=0)
    labeled_count: int = Field(ge=0)
    null_value_count: int = Field(ge=0)
    nonfinite_value_count: int = Field(ge=0)
    unaligned_count: int = Field(ge=0)
    eligible_count: int | None = Field(default=None, ge=0)
    missing_row_count: int | None = Field(default=None, ge=0)
    immature_label_count: int | None = Field(default=None, ge=0)
    unpriced_label_count: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_counts(self) -> "FactorEvaluationSample":
        """Reconcile candidate rows and the finite subset with mature labels."""
        if (
            self.candidate_count
            != self.valid_value_count
            + self.null_value_count
            + self.nonfinite_value_count
            or self.labeled_count > self.valid_value_count
            or self.instrument_count > self.candidate_count
        ):
            raise ValueError("inconsistent factor evaluation sample counts")
        counts = (
            self.eligible_count,
            self.missing_row_count,
            self.immature_label_count,
        )
        if counts != (None, None, None):
            eligible, missing, immature = counts
            if (
                missing is None
                or eligible != self.candidate_count + missing
                or immature
                != self.valid_value_count
                - self.labeled_count
                - (self.unpriced_label_count or 0)
            ):
                raise ValueError("inconsistent decision membership coverage")
        return self


class QuantileForwardReturns(BaseModel):
    """One quantile's equal-weight close-to-close forward returns as fractions."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    quantile: int = Field(ge=1)
    returns: tuple[float | None, ...]
    sample_counts: tuple[Annotated[int, Field(ge=0)], ...] | None = None


class FactorLabelExclusion(BaseModel):
    """Instruments sharing the same exact decision, exit and exclusion reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trade_date: date
    exit_date: date | None = None
    reason: Literal[
        "immature",
        "entry_suspended",
        "exit_suspended",
        "exit_delisted",
        "entry_unpriced",
        "exit_unpriced",
        "invalid_return",
    ]
    instrument_ids: tuple[int, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_endpoint(self) -> "FactorLabelExclusion":
        """An unresolved exit is available only for an immature label."""
        if (self.reason == "immature") != (self.exit_date is None) or (
            self.exit_date is not None and self.exit_date <= self.trade_date
        ):
            raise ValueError("invalid label exclusion endpoint")
        return self


class GrossForwardReturns(BaseModel):
    """Per-date diagnostics on the saved Rank IC axis."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    label_end_dates: tuple[date, ...]
    quantiles: tuple[QuantileForwardReturns, ...]
    spread: tuple[float | None, ...]
    instruments: tuple[str, ...]
    label_exclusions: tuple[FactorLabelExclusion, ...] | None = None
