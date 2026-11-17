"""Measure verified summary/pages on one pinned real participation file.

Run each repeat in a fresh process. OS cache is uncontrolled; no application
cache is used. The checksum passes are included in every measured query.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import resource
import sys
import time
from pathlib import Path

import polars as pl
from ditto_application.artifact_evidence import (
    participation_page,
    participation_summary,
)
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord

MIN_ROWS = 17_800_000


def measure(path: Path, identity: str) -> dict:
    """The caller supplies an identity fixed before measurement, never mtime."""
    record = StrategyArtifactRecord(
        artifact_id="local-035:participation",
        strategy_id="measurement-only",
        run_id="local-035",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path=str(path.parent),
        metadata={
            "evidence_files": {"participation": {"file": path.name, "sha256": identity}}
        },
    )
    results = []
    for phase in ("first", "repeat"):
        started = time.perf_counter()
        summary = participation_summary(record)
        summary_s = time.perf_counter() - started
        if summary["rows"] < MIN_ROWS:
            raise ValueError("scale acceptance requires at least 17.8 million rows")
        started = time.perf_counter()
        page = participation_page(
            record, identity=identity, trade_date=str(summary["start"]), limit=100
        )
        page_s = time.perf_counter() - started
        assert len(page["items"]) == min(100, page["total"])
        results.append(
            {
                "phase": phase,
                "summary_s": summary_s,
                "page_s": page_s,
                "summary_bytes": len(json.dumps(summary).encode()),
                "page_bytes": len(json.dumps(page).encode()),
                "summary": summary,
                "page_total": page["total"],
            }
        )
    return {
        "source": str(path),
        "sha256": identity,
        "file_bytes": path.stat().st_size,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "polars": pl.__version__,
        "os_cache": "uncontrolled",
        "object_cache": False,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        "measurements": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    result = measure(args.file, args.sha256)
    result["script_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    print(json.dumps(result, indent=2, ensure_ascii=False))
