"""Zero-DI Python/Jupyter research facade client (Stage S4C, local-204 / local-225)."""

from __future__ import annotations

from pathlib import Path

from ditto_application.processes.research.sdk import ResearchWorkspace

__all__ = [
    "ResearchClient",
    "open_research_client",
]


class ResearchClient(ResearchWorkspace):
    """Canonical zero-DI research client facade over Lake v2 & Factor Lab."""


def open_research_client(
    data_root: str | Path,
    *,
    state_root: str | Path | None = None,
    read_only: bool = True,
) -> ResearchClient:
    """Open a zero-DI ``ResearchClient`` (strictly read-only by default)."""
    return ResearchClient(
        data_root=data_root,
        state_root=state_root,
        read_only=read_only,
    )
