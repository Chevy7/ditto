"""Actual immutable inputs used by a factor evaluation."""

from dataclasses import dataclass
from re import fullmatch


@dataclass(frozen=True, slots=True)
class FactorEvaluationInput:
    """Bind values and labels to one canonical version and one materialized run."""

    data_version_id: str
    factor_run_id: str
    factor_manifest_hash: str
    data_limitations: tuple[str, ...]

    def __post_init__(self) -> None:
        """Reject incomplete or ambiguous input identities."""
        if type(self.data_version_id) is not str or (
            fullmatch(r"[0-9a-f]{64}", self.data_version_id) is None
            and fullmatch(r"lake-v2:[a-z0-9_]+:gen-[0-9]+", self.data_version_id)
            is None
        ):
            raise ValueError("factor evaluation input requires an exact digest")
        if (
            type(self.factor_manifest_hash) is not str
            or fullmatch(r"[0-9a-f]{64}", self.factor_manifest_hash) is None
        ):
            raise ValueError("factor evaluation input requires an exact digest")
        if not self.factor_run_id or self.factor_run_id != self.factor_run_id.strip():
            raise ValueError("factor evaluation input requires a materialized run")
        if type(self.data_limitations) is not tuple or any(
            type(item) is not str or not item.strip() for item in self.data_limitations
        ):
            raise ValueError("factor evaluation input requires explicit limitations")
