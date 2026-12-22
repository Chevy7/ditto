"""Single leaf authority exporting the shared Loguru logger without package cycles."""

from __future__ import annotations

from loguru import logger

__all__ = ["logger"]
