"""Zero-DI Python/Jupyter research facade client (Stage S4C, local-204)."""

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
) -> ResearchClient:
    """Open a read-only zero-DI ``ResearchClient`` for notebook/script research."""
    return ResearchClient(data_root=data_root, state_root=state_root)
