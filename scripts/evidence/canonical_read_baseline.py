"""Measure the production canonical reader against identical native Parquet reads.

Run from the repository root as a module: scripts.evidence.canonical_read_baseline.
The input names an isolated publication and explicit CanonicalRead requests. This
measures storage, not source preparation, PIT eligibility or an application P1.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import polars as pl
from ditto_data.services import canonical_data
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)
from scripts.evidence.versioned_parquet_baseline import (
    MIN_REPEATS,
    digest,
    peak_rss,
    write_json,
)


def identities() -> dict[str, str]:
    return {
        "script": digest(Path(__file__).read_bytes()),
        "reader": digest(Path(canonical_data.__file__).read_bytes()),
        "lock": digest(Path("uv.lock").read_bytes()),
    }


def prepare_workload(manifest_path: Path, output: Path) -> Path:
    """Preserve every retained layout row in an explicitly limited I/O workload."""
    payload = manifest_path.read_bytes()
    manifest = json.loads(payload)
    output.mkdir(exist_ok=False, parents=True)
    frames = {}
    observations = []
    for name, spec in manifest["datasets"].items():
        parts = []
        for part in spec["files"]:
            data = (manifest_path.parent / part["path"]).read_bytes()
            if digest(data) != part["sha256"]:
                raise ValueError("retained workload input changed")
            frame = pl.read_parquet(data)
            if {"source_snapshot_id", "_baseline_row"} & set(frame.columns):
                raise ValueError("workload already has provenance or ordinal columns")
            source = f"retained-baseline:sha256:{part['sha256']}"
            observations.append(source)
            parts.append(frame.with_columns(pl.lit(source).alias("source_snapshot_id")))
        frames[name] = pl.concat(parts, how="diagonal").with_row_index("_baseline_row")
    lookup = (
        pl.concat(
            [
                frame.select("source_ticker", "instrument_id")
                for frame in frames.values()
                if {"source_ticker", "instrument_id"} <= set(frame.columns)
            ]
        )
        .unique()
        .sort("source_ticker")
    )
    if lookup["source_ticker"].is_duplicated().any():
        raise ValueError("retained workload has ambiguous instrument identities")
    datasets = {}
    notes = {}
    for name, original in frames.items():
        frame = (
            original
            if "instrument_id" in original.columns
            else original.join(lookup, on="source_ticker", how="left").sort(
                "_baseline_row"
            )
        )
        if not frame.select(original.columns).equals(original):
            raise ValueError("workload mapping changed original rows")
        notes[name] = {
            "rows": frame.height,
            "unmapped_instrument_rows": frame["instrument_id"].null_count(),
        }
        datasets[name] = CanonicalDataset(
            frame, manifest["datasets"][name]["date_column"], ("_baseline_row",)
        )
    inputs = PublicationInputs(
        source_observations=tuple(sorted(set(observations))),
        source_cutoff=datetime.now(UTC),
        mapping_hash=digest(lookup.write_json().encode()),
        rules_hash=digest(b"unchanged retained rows; baseline row ordinal key"),
        code_hash=digest(json.dumps(identities(), sort_keys=True).encode()),
        environment_hash=identities()["lock"],
        limitations=(
            "Storage benchmark only; not prepared market coverage or certified PIT. "
            "Unresolved financial identities remain null; "
            "every retained row is preserved.",
        ),
        scope_key="local-050-storage-benchmark",
        context={"layout_manifest_sha256": digest(payload), "datasets": notes},
    )
    service = CanonicalDataService(output / "canonical")
    started = time.perf_counter()
    version = service.publish(datasets, inputs)
    write_json(
        output / "preparation.json",
        {
            "purpose": "storage workload only, not full source preparation",
            "identities": identities(),
            "layout_manifest_sha256": digest(payload),
            "datasets": notes,
            "version_id": version,
            "publication_s": time.perf_counter() - started,
            "peak_rss_bytes": peak_rss(),
        },
    )
    queries = _workload_queries(manifest, lookup)
    config = output / "config.json"
    write_json(
        config,
        {
            "root": str((output / "canonical").resolve()),
            "version_id": version,
            "queries": queries,
        },
    )
    return config


def _workload_queries(manifest: dict, lookup: pl.DataFrame) -> dict:
    queries = {}
    for name, original in manifest["queries"].items():
        query = {
            "dataset": original["dataset"],
            "start": original["load_start"],
            "end": original["end"],
        }
        if "columns" in original:
            query["columns"] = original["columns"]
        if "members" in original:
            members = original["members"]
            if isinstance(members[0], str):
                selected = lookup.filter(pl.col("source_ticker").is_in(members))
                if selected.height != len(members):
                    raise ValueError("requested workload member lacks an identity")
                members = selected["instrument_id"].to_list()
            query["instrument_ids"] = members
        queries[name] = query
    return queries


@contextmanager
def count_object_reads(root):
    """Measure bytes returned by Python reads of canonical objects."""
    counts = Counter()
    open_file = Path.open

    def measured_open(path, *args, **kwargs):
        stream = open_file(path, *args, **kwargs)
        if path.parent == root / "objects":
            original_read = stream.read

            def read(*args, **kwargs):
                data = original_read(*args, **kwargs)
                counts[path.name] += len(data)
                return data

            stream.read = read
        return stream

    with patch.object(Path, "open", measured_open):
        yield counts


def sample(config_path: Path, case: dict) -> dict:
    payload = config_path.read_bytes()
    if digest(payload) != case["config_sha256"] or identities() != case["identities"]:
        raise ValueError("measurement inputs or implementation changed")
    config = json.loads(payload)
    root = Path(config["root"]).resolve()
    spec = config["queries"][case["query"]]
    query = CanonicalRead(
        start=date.fromisoformat(spec["start"]),
        end=date.fromisoformat(spec["end"]),
        instrument_ids=tuple(spec["instrument_ids"])
        if "instrument_ids" in spec
        else None,
        columns=tuple(spec["columns"]) if "columns" in spec else None,
    )
    service = CanonicalDataService(root)
    started = time.perf_counter()
    bound = service.bind(config["version_id"])
    binding_s = time.perf_counter() - started
    definition = bound.manifest.datasets[spec["dataset"]]
    files = [
        part
        for part in definition.files
        if part.start <= query.end and part.end >= query.start
    ]
    if not files:
        raise ValueError("empty benchmark workload")
    scan = pl.scan_parquet(
        [root / "objects" / f"{part.sha256}.parquet" for part in files]
    ).filter(pl.col(definition.date_column).is_between(query.start, query.end))
    if query.instrument_ids is not None:
        scan = scan.filter(pl.col("instrument_id").is_in(query.instrument_ids))
    if query.columns is not None:
        scan = scan.select(query.columns)

    with count_object_reads(root) as reads:
        initial_load_s = None
        if case["mode"] == "repeat":
            started = time.perf_counter()
            service.read(bound, spec["dataset"], query)
            initial_load_s = time.perf_counter() - started
            reads.clear()
        started = time.perf_counter()
        frame = (
            scan.collect()
            if case["mode"] == "direct"
            else service.read(bound, spec["dataset"], query)
        )
        elapsed = time.perf_counter() - started
        rss = peak_rss()
    if frame.is_empty():
        raise ValueError("empty benchmark workload")
    # Equality verification is outside timing/RSS; every sample gets a new process.
    reference = (
        service.read(bound, spec["dataset"], query)
        if case["mode"] == "direct"
        else scan.collect()
    )
    if not frame.equals(reference):
        raise ValueError("native and canonical materialized frames differ")
    return {
        **case,
        "binding_s": binding_s,
        "elapsed_s": elapsed,
        "initial_load_s": initial_load_s,
        "rows": frame.height,
        "columns": frame.width,
        "estimated_frame_bytes": frame.estimated_size(),
        "selected_file_bytes": sum(part.size for part in files),
        "verified_object_read_bytes": None
        if case["mode"] == "direct"
        else reads.total(),
        "native_scan_read_bytes": None,
        "physical_disk_read_bytes": None,
        "peak_rss_bytes": rss,
        "frames_equal": True,
    }


def measure(config_path: Path, output: Path, repeats: int) -> None:
    if repeats < MIN_REPEATS:
        raise ValueError("at least five paired repeats are required")
    payload = config_path.read_bytes()
    config = json.loads(payload)
    fixed = {"config_sha256": digest(payload), "identities": identities()}
    samples = []
    for query in config["queries"]:
        for repeat in range(repeats):
            modes = ["direct", "cold", "repeat"]
            for mode in modes if repeat % 2 == 0 else reversed(modes):
                case = {**fixed, "query": query, "mode": mode, "repeat": repeat}
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "scripts.evidence.canonical_read_baseline",
                        "sample",
                        str(config_path),
                        json.dumps(case),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=300,
                )
                samples.append(json.loads(result.stdout))
        print(f"measured {query}", file=sys.stderr, flush=True)
    summary = []
    for query in config["queries"]:
        p0 = statistics.median(
            row["elapsed_s"]
            for row in samples
            if row["query"] == query and row["mode"] == "direct"
        )
        for mode in ("direct", "cold", "repeat"):
            rows = [
                row for row in samples if row["query"] == query and row["mode"] == mode
            ]
            elapsed = [row["elapsed_s"] for row in rows]
            budget = max(1.5 * p0, p0 + 2) if mode == "cold" else max(1.2 * p0, p0 + 1)
            summary.append(
                {
                    "query": query,
                    "mode": mode,
                    "median_s": statistics.median(elapsed),
                    "min_s": min(elapsed),
                    "max_s": max(elapsed),
                    "max_rss_bytes": max(row["peak_rss_bytes"] for row in rows),
                    "budget_s": None if mode == "direct" else budget,
                    "budget_met": None
                    if mode == "direct"
                    else statistics.median(elapsed) <= budget,
                }
            )
    if (
        digest(config_path.read_bytes()) != fixed["config_sha256"]
        or identities() != fixed["identities"]
    ):
        raise ValueError("measurement inputs or implementation changed")
    write_json(
        output,
        {
            **fixed,
            "code_sha": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "config": config,
            "machine": platform.platform(),
            "python": platform.python_version(),
            "polars": pl.__version__,
            "threads": pl.thread_pool_size(),
            "cpus": os.cpu_count(),
            "cache_condition": (
                "new process per sample; OS cache uncontrolled; repeat follows "
                "one load using default production cache budget"
            ),
            "read_bytes_note": (
                "verified object bytes count actual Python binary read buffers; "
                "native scanner and physical disk bytes unmeasured"
            ),
            "scope": (
                "production storage only; not source preparation, "
                "application P1 or qualified market publication"
            ),
            "samples": samples,
            "summary": summary,
            "binding_p95_s": statistics.quantiles(
                [row["binding_s"] for row in samples], n=100
            )[94],
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("manifest", type=Path)
    prepare_parser.add_argument("output", type=Path)
    measure_parser = sub.add_parser("measure")
    measure_parser.add_argument("config", type=Path)
    measure_parser.add_argument("output", type=Path)
    measure_parser.add_argument("--repeats", type=int, default=5)
    sample_parser = sub.add_parser("sample")
    sample_parser.add_argument("config", type=Path)
    sample_parser.add_argument("case")
    args = parser.parse_args()
    if args.command == "prepare":
        print(prepare_workload(args.manifest, args.output))
    elif args.command == "measure":
        measure(args.config, args.output, args.repeats)
    else:
        print(json.dumps(sample(args.config, json.loads(args.case))))


if __name__ == "__main__":
    main()
