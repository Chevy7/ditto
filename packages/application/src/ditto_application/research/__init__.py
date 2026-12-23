"""Public zero-DI Python / Jupyter research facade for Ditto Data Lake v2."""

from __future__ import annotations

from pathlib import Path

from ditto_application.processes.research.sdk import (
    ResearchWorkspace,
    SdkFactorEvalOptions,
    SdkPanelOptions,
    backtest_track2,
    evaluate_factor,
    export_parquet,
    load_panel,
    register_external_signal,
)

__all__ = [
    "ResearchClient",
    "SdkFactorEvalOptions",
    "SdkPanelOptions",
    "backtest_track2",
    "evaluate_factor",
    "export_parquet",
    "load_panel",
    "open_research_client",
    "register_external_signal",
]


class ResearchClient(ResearchWorkspace):
    """Canonical zero-DI Ditto research client bound to a local data root."""


def open_research_client(
    data_root: str | Path,
    *,
    state_root: str | Path | None = None,
) -> ResearchClient:
    """Open a zero-DI ``ResearchClient`` bound to ``data_root``."""
    return ResearchClient(data_root, state_root=state_root)
