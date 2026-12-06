"""Immutable bindings of the default workstation's recoverable data inputs."""

from datetime import date
from hashlib import sha256
from typing import Annotated, Literal

import orjson
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class WorkstationBaselineChanged(ValueError):
    """A publication or the active combination advanced concurrently."""


class BaselinePublication(BaseModel):
    """One qualified canonical scope and its actual business-date window."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    scope_key: str
    version_id: _Digest
    first: date
    through: date
    source_cutoff: AwareDatetime


class BaselineObservation(BaseModel):
    """A supplementary publication pinned to its source receipt and cutoff."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    dataset: str
    source: str
    snapshot_id: str
    checksum: str
    first: date
    through: date
    knowledge_cutoff: AwareDatetime
    version_id: _Digest | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def scope_key(self) -> str:
        """Identify the exact source receipt and its visibility window."""
        content = self.model_dump(mode="json", exclude={"version_id"})
        digest = sha256(orjson.dumps(content, option=orjson.OPT_SORT_KEYS)).hexdigest()
        return f"workstation_observation_{digest}"


class WorkstationBaseline(BaseModel):
    """One selection of canonical and source inputs that can be reopened by ID."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    format_version: Literal[1] = 1
    publications: tuple[BaselinePublication, ...] = Field(min_length=1)
    observations: tuple[BaselineObservation, ...] = ()

    def content(self) -> bytes:
        """Serialize exact scope and cutoff bindings for durable registration."""
        return orjson.dumps(self.model_dump(mode="json"), option=orjson.OPT_SORT_KEYS)

    @property
    def baseline_id(self) -> str:
        """Compute the fixed identity independently of the active pointer."""
        return sha256(self.content()).hexdigest()

    @property
    def version_ids(self) -> set[str]:
        """Return every standard publication explicitly bound by the baseline."""
        return {item.version_id for item in self.publications} | {
            item.version_id for item in self.observations if item.version_id is not None
        }

    def select(self, scopes: tuple[str, ...]) -> dict[str, str]:
        """Select within one baseline, requiring a common date for joint use."""
        selected = {p.scope_key: p for p in self.publications if p.scope_key in scopes}
        if not selected or selected.keys() != set(scopes):
            raise ValueError("workstation baseline lacks a required publication scope")
        if len({p.through for p in selected.values()}) != 1:
            raise ValueError("requested scopes are waiting for the same business date")
        return {scope: item.version_id for scope, item in selected.items()}
