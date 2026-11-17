"""local-050 layout/load experiment; never a publisher or PIT certification.

Input JSON describes explicit local Parquet files, date/key columns and narrow
projections. Prepare copies their bytes before sorting/repartitioning; it never
normalizes, deduplicates or substitutes latest data. Results are I/O evidence,
not an application P1, a full source build or a qualified research result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import polars as pl

MIN_REPEATS = 5


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_bytes())


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def prepare(source: Path, output: Path) -> Path:
    """Pin local inputs and compare year/month layouts without changing rows."""
    source_bytes = source.read_bytes()
    config = json.loads(source_bytes)
    output.mkdir(parents=True, exist_ok=False)
    (output / "source.json").write_bytes(source_bytes)
    datasets = {}
    for name, spec in config["datasets"].items():
        # Names come from the operator's local configuration, never from a source.
        if not name.isidentifier():
            raise ValueError(f"invalid dataset name: {name}")
        pinned = output / "inputs" / name
        pinned.mkdir(parents=True)
        inputs = []
        for index, original in enumerate(spec["files"]):
            payload = Path(original).read_bytes()
            target = pinned / f"{index:05d}.parquet"
            target.write_bytes(payload)
            inputs.append(
                {
                    "path": str(target.relative_to(output)),
                    "source": original,
                    "sha256": digest(payload),
                    "bytes": len(payload),
                }
            )
        if not inputs:
            raise ValueError(f"no files: {name}")
        frame = pl.concat(
            [pl.read_parquet(output / p["path"]) for p in inputs], how="diagonal"
        )
        date_key = spec["date_column"]
        if frame[date_key].null_count():
            raise ValueError(f"undated rows require an explicit workload: {name}")
        frame = frame.with_columns(pl.col(date_key).cast(pl.Date)).sort(spec["sort"])
        layouts = {}
        for layout, fmt in [("year", "%Y"), ("month", "%Y-%m")]:
            target_dir = output / layout / name
            target_dir.mkdir(parents=True)
            start = time.perf_counter()
            files = []
            for key, grouped in (
                frame.with_columns(
                    pl.col(date_key).dt.strftime(fmt).alias("_partition")
                )
                .partition_by("_partition", as_dict=True, maintain_order=True)
                .items()
            ):
                partition = grouped.drop("_partition")
                path = target_dir / f"{key[0]}.parquet"
                partition.write_parquet(
                    path, compression="zstd", row_group_size=100_000
                )
                payload = path.read_bytes()
                # Equality is checked outside the load timings, including dtypes.
                if not partition.equals(pl.read_parquet(payload)):
                    raise ValueError(f"partition round trip changed content: {path}")
                files.append(
                    {
                        "path": str(path.relative_to(output)),
                        "sha256": digest(payload),
                        "bytes": len(payload),
                        "rows": partition.height,
                        "start": partition[date_key].min().isoformat(),
                        "end": partition[date_key].max().isoformat(),
                    }
                )
            layouts[layout] = {
                "files": files,
                "layout_write_verify_s": time.perf_counter() - start,
            }
        datasets[name] = {
            **spec,
            "files": inputs,
            "layouts": layouts,
            "rows": frame.height,
            "schema": {column: str(dtype) for column, dtype in frame.schema.items()},
        }
        print(f"prepared {name}: {frame.height} rows", file=sys.stderr, flush=True)
    manifest = output / "manifest.json"
    write_json(
        manifest,
        {
            "purpose": "layout experiment, not a published version",
            "source_config_sha256": digest(source_bytes),
            "datasets": datasets,
            "queries": config["queries"],
        },
    )
    return manifest


def select_files(manifest: dict, dataset: str, layout: str, query: dict) -> list[dict]:
    """Select physical partitions by the complete load window, including warmup."""
    start, end = query["load_start"], query["end"]
    if date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError("inverted load window")
    selected = [
        f
        for f in manifest["datasets"][dataset]["layouts"][layout]["files"]
        if f["start"] <= end and f["end"] >= start
    ]
    if not selected:
        raise ValueError(f"no selected partitions: {dataset}")
    return selected


def load(
    root: Path, spec: dict, files: list[dict], query: dict, *, verified: bool
) -> tuple[pl.DataFrame, dict]:
    """Hash and parse the very same immutable byte buffers; no reopen race."""
    started = time.perf_counter()
    sources: list = [root / f["path"] for f in files]
    read_hash_s = 0.0
    if verified:
        sources = []
        for entry in files:
            payload = (root / entry["path"]).read_bytes()
            if len(payload) != entry["bytes"] or digest(payload) != entry["sha256"]:
                raise ValueError(f"file integrity mismatch: {entry['path']}")
            sources.append(payload)
        read_hash_s = time.perf_counter() - started
    frame = pl.scan_parquet(sources).filter(
        pl.col(spec["date_column"]).is_between(
            date.fromisoformat(query["load_start"]), date.fromisoformat(query["end"])
        )
    )
    if query.get("members"):
        frame = frame.filter(pl.col(spec["entity_column"]).is_in(query["members"]))
    if query.get("columns"):
        frame = frame.select(query["columns"])
    result = frame.collect()
    if result.is_empty():
        raise ValueError("empty benchmark workload cannot establish a load budget")
    return result, {
        "elapsed_s": time.perf_counter() - started,
        "read_and_hash_s": read_hash_s,
        "selected_file_bytes": sum(f["bytes"] for f in files),
        "verified_read_bytes": sum(len(p) for p in sources) if verified else 0,
        "native_scan_read_bytes": None,
        "disk_read_bytes": None,
        "rows": result.height,
        "columns": result.width,
    }


def peak_rss() -> int:
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def require_script_identity(expected: str) -> None:
    if digest(Path(__file__).read_bytes()) != expected:
        raise ValueError("benchmark script changed")


def sample(manifest_path: Path, case: dict) -> dict:
    require_script_identity(case["script_sha256"])
    started = time.perf_counter()
    manifest_bytes = manifest_path.read_bytes()
    if digest(manifest_bytes) != case["manifest_sha256"]:
        raise ValueError("benchmark manifest changed")
    manifest = json.loads(manifest_bytes)
    query = manifest["queries"][case["query"]]
    spec = manifest["datasets"][query["dataset"]]
    files = select_files(manifest, query["dataset"], case["layout"], query)
    binding_s = time.perf_counter() - started
    frame, result = load(
        manifest_path.parent, spec, files, query, verified=case["mode"] != "direct"
    )
    if case["mode"] == "reuse":
        # Request-scoped materialized input, no speculative general cache.
        started = time.perf_counter()
        reused = frame.clone()
        result = {
            **result,
            "initial_verified_load_s": result["elapsed_s"],
            "elapsed_s": time.perf_counter() - started,
            "read_and_hash_s": 0.0,
            "verified_read_bytes": 0,
            "selected_file_bytes": 0,
        }
        if not reused.equals(frame):
            raise ValueError("materialized input changed")
    result["peak_rss_bytes"] = peak_rss()
    result["manifest_binding_s"] = binding_s
    # Native path and verified bytes must produce the same fully materialized
    # frame. Do this after timing/RSS capture; the next sample is a new process.
    reference, _ = load(manifest_path.parent, spec, files, query, verified=True)
    if not frame.equals(reference):
        raise ValueError("direct/verified output mismatch")
    return {**case, **result}


def measure(manifest: Path, output: Path, repeats: int) -> None:
    if repeats < MIN_REPEATS:
        raise ValueError("paired load measurements require at least five repeats")
    sha = digest(manifest.read_bytes())
    script_sha = digest(Path(__file__).read_bytes())
    inventory = read_json(manifest)
    samples = []
    for name in inventory["queries"]:
        for layout in ["year", "month"]:
            for repeat in range(repeats):
                modes = ["direct", "verified", "reuse"]
                if repeat % 2:
                    modes.reverse()
                for mode in modes:
                    case = {
                        "query": name,
                        "layout": layout,
                        "mode": mode,
                        "repeat": repeat,
                        "manifest_sha256": sha,
                        "script_sha256": script_sha,
                    }
                    completed = subprocess.run(
                        [
                            sys.executable,
                            __file__,
                            "sample",
                            str(manifest),
                            json.dumps(case),
                        ],
                        capture_output=True,
                        text=True,
                        check=True,
                        timeout=300,
                    )
                    samples.append(json.loads(completed.stdout))
            print(f"measured {name}/{layout}", file=sys.stderr, flush=True)
    summary = []
    for name in inventory["queries"]:
        for layout in ["year", "month"]:
            p0 = statistics.median(
                s["elapsed_s"]
                for s in samples
                if s["query"] == name
                and s["layout"] == layout
                and s["mode"] == "direct"
            )
            for mode in ["direct", "verified", "reuse"]:
                rows = [
                    s
                    for s in samples
                    if s["query"] == name
                    and s["layout"] == layout
                    and s["mode"] == mode
                ]
                elapsed = [s["elapsed_s"] for s in rows]
                budget = (
                    max(1.5 * p0, p0 + 2)
                    if mode == "verified"
                    else max(1.2 * p0, p0 + 1)
                )
                summary.append(
                    {
                        "query": name,
                        "layout": layout,
                        "mode": mode,
                        "median_s": statistics.median(elapsed),
                        "min_s": min(elapsed),
                        "max_s": max(elapsed),
                        "max_rss_bytes": max(s["peak_rss_bytes"] for s in rows),
                        "load_budget_s": None if mode == "direct" else budget,
                        "load_budget_met": None
                        if mode == "direct"
                        else statistics.median(elapsed) <= budget,
                    }
                )
    require_script_identity(script_sha)
    write_json(
        output,
        {
            "code_sha": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "script_sha256": script_sha,
            "uv_lock_sha256": digest(Path("uv.lock").read_bytes()),
            "machine": platform.platform(),
            "python": platform.python_version(),
            "polars": pl.__version__,
            "polars_threads": pl.thread_pool_size(),
            "logical_cpus": os.cpu_count(),
            "cache_condition": (
                "new process per sample; OS cache uncontrolled; "
                "reuse timed after verified load"
            ),
            "read_bytes_note": (
                "verified_read_bytes counts read_bytes buffers exactly; "
                "native scan and physical disk bytes unmeasured"
            ),
            "p1": (
                "not measured: this experiment does not execute "
                "PIT/features/engine/results"
            ),
            "manifest_sha256": sha,
            "samples": samples,
            "summary": summary,
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("source", type=Path)
    prep.add_argument("output", type=Path)
    run = sub.add_parser("measure")
    run.add_argument("manifest", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--repeats", type=int, default=MIN_REPEATS)
    worker = sub.add_parser("sample")
    worker.add_argument("manifest", type=Path)
    worker.add_argument("case")
    args = parser.parse_args()
    if args.command == "prepare":
        print(prepare(args.source, args.output))
    elif args.command == "measure":
        measure(args.manifest, args.output, args.repeats)
    else:
        print(json.dumps(sample(args.manifest, json.loads(args.case))))


if __name__ == "__main__":
    main()
