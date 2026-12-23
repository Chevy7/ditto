"""Same-package zero-DI research SDK facade (`ditto_application.research`)."""

from __future__ import annotations

from ditto_application.research.client import ResearchClient, open_research_client

__all__ = [
    "ResearchClient",
    "open_research_client",
]
