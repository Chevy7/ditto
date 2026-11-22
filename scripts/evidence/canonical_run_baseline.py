"""Pair real backtest runs with a direct Parquet lower bound.

Use a disposable runtime, with no concurrent object writers. The direct path
verifies the complete pinned archive up front, then opens its Parquet objects.
Both paths use the same data filters, PIT and execution engine and persist their
results. Each worker measures a cold process followed by same-process sweeps.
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
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from tempfile import gettempdir
from typing import Literal
from unittest.mock import patch
from uuid import uuid4

import orjson
import polars as pl
from ditto_application.builders.service_factory import BacktestRuntimeBuilder
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
    BacktestService,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.backtest_serialization import (
    serialize_report,
)
from ditto_apps.config.runtime import configured_state_root
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_backtest._account_checkpoint import BacktestAccountStateSnapshot
from ditto_backtest._statistics_types import BacktestReport
from ditto_backtest.engine import EngineLoop
from ditto_data.services.canonical_data import BoundPublication, CanonicalDataService
from scripts.evidence.canonical_read_baseline import count_object_reads
from tooling.dev.supervisor import isolated_runtime_environment
from tooling.release.environment_identity import environment_identity


def _source_revision() -> str:
    paths = [
        ":(glob)packages/*/src/**",
        "apps/backend/src",
        "scripts/evidence/canonical_run_baseline.py",
        "scripts/evidence/canonical_read_baseline.py",
        "tooling/dev/supervisor.py",
        "tooling/release/environment_identity.py",
        "uv.lock",
        ".python-version",
        "deploy/docker/Dockerfile",
    ]
    if subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *paths]
    ):
        raise ValueError(
            "paired measurements require committed runtime and benchmark sources"
        )
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


def _verified_result(report: BacktestReport, folder: Path) -> dict:
    saved = orjson.loads((folder / "backtest_report.json").read_bytes())
    metadata, tables = serialize_report(report)
    expected = orjson.loads(metadata)
    expected.pop("rebalance_freq")  # The run config supplies this writer option.
    if (
        not report.fill_log
        or report.final_account_state is None
        or not report.account_series
    ):
        raise ValueError("benchmark requires actual fills and daily account states")
    if any(
        saved.get(key) != value or key not in saved for key, value in expected.items()
    ):
        raise ValueError("persisted report differs from engine results")
    economic = {key: saved[key] for key in expected if key != "run_id"}
    for name, frame in tables.items():
        persisted = pl.read_parquet(folder / f"{name}.parquet")
        if persisted.schema != frame.schema or not persisted.equals(frame):
            raise ValueError(f"persisted {name} differs from engine results")
        economic[name] = persisted.to_dicts()
    fees = saved["fee_statement"]
    if fees["final_cash"] != report.final_account_state.cash.total or [
        (row["fill_id"], row["total_fee"]) for row in fees["fills"]
    ] != [(fill.fill_id, fill.fee) for fill in report.fill_log]:
        raise ValueError("persisted fees differ from settled cash or fills")
    economic["fees"] = fees
    economic["daily_accounts"] = [
        (day, BacktestAccountStateSnapshot.from_account_view(account).to_payload())
        for day, account in report.account_series
    ]
    return economic


def _require_disposable_state(state: Path, repo: Path) -> None:
    """Only permit an independent benchmark copy under cache or temporary storage."""
    scratch_roots = {
        (repo / ".cache").resolve(),
        Path(gettempdir()).resolve(),
    }
    protected = {(repo / "data").resolve()}
    if runtime_root := configured_state_root():
        protected.add(runtime_root.resolve())
    worktrees = subprocess.check_output(
        ["git", "worktree", "list", "--porcelain", "-z"], text=True
    )
    protected.update(
        (Path(record.removeprefix("worktree ")) / "data").resolve()
        for record in worktrees.split("\0")
        if record.startswith("worktree ")
    )
    if (
        not any(root in state.parents for root in scratch_roots)
        or any(
            state.is_relative_to(root) or root.is_relative_to(state)
            for root in protected
        )
        or not (state / "canonical/catalog.sqlite").is_file()
    ):
        raise ValueError(
            "select a prepared disposable state copy under cache or temporary storage"
        )
    if any(
        path.is_symlink() or (path.is_file() and path.stat().st_nlink > 1)
        for path in state.rglob("*")
    ):
        raise ValueError(
            "benchmark state must own its files without symbolic or hard links"
        )


def _configure_state(config: dict) -> tuple[Path, str]:
    state = Path(config["state_copy"]).resolve()
    repo = Path.cwd()
    _require_disposable_state(state, repo)
    code = _source_revision()
    environment = isolated_runtime_environment(repo, os.environ)
    environment.update(
        DITTO_STATE_ROOT=str(state),
        DITTO_CACHE_ROOT=str(state / "cache"),
        SQLITE_PATH=str(state / "metadata/metadata.sqlite"),
        DITTO_TRADING_SQLITE_PATH=str(state / "trading/trading.sqlite"),
        DITTO_LOG_DIR=str(state / "logs"),
        LOG_DIR=str(state / "logs"),
        PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
        OTEL_SDK_DISABLED="true",
        DITTO_RESEARCH_CODE_VERSION=code,
        DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=environment_identity(
            repo, platform=f"{sys.platform}/{platform.machine()}"
        ),
    )
    os.environ.clear()
    os.environ.update(environment)
    return state, code


type Mode = Literal["ordinary", "prebound", "parquet"]


def _archive_hooks(
    root: Path,
    version: str,
    mode: Mode,
    selected: BoundPublication | None,
    observed: dict[str, Counter],
):
    original_bind = CanonicalDataService.bind
    original_definition = CanonicalDataService._read_definition
    original_read_file = CanonicalDataService._read_file

    def bind(service, version_id=None, *, scope_key=None, historical_valuation=False):
        if selected is None:
            return original_bind(
                service,
                version_id,
                scope_key=scope_key,
                historical_valuation=historical_valuation,
            )
        if (
            service.root != root
            or version_id != version
            or scope_key not in (None, selected.manifest.inputs.scope_key)
        ):
            raise ValueError("baseline requested a different publication")
        service.assert_usable(version)
        return selected

    def read_definition(service, bound, dataset, query):
        if service.root != root or bound.version_id != version:
            raise ValueError("baseline requested a different publication")
        observed["plan"][(dataset, str(query))] += 1
        return original_definition(service, bound, dataset, query)

    def read_file(service, definition, part, scan_directory=None):
        if service.root != root:
            raise ValueError("baseline requested a different object store")
        observed["logical_reads"][part.sha256] += part.size
        if mode == "parquet":
            return pl.scan_parquet(root / "objects" / f"{part.sha256}.parquet")
        return original_read_file(service, definition, part, scan_directory)

    return [
        (CanonicalDataService, "bind", bind, "bind"),
        (CanonicalDataService, "_read_definition", read_definition, "definition"),
        (CanonicalDataService, "_read_file", read_file, "physical_open"),
    ]


def sample(config: dict, mode: Mode, repeats: int) -> list[dict]:
    state, code = _configure_state(config)
    root = state / "canonical"
    version = config["data_version_id"]
    output = state / "benchmark-results"
    canonical = CanonicalDataService(root)
    direct = mode != "ordinary"
    setup_clock = time.perf_counter()
    selected = canonical.bind(version) if direct else None
    if mode == "parquet" and selected is not None:
        canonical.verify_objects(selected)
    setup_seconds = time.perf_counter() - setup_clock if direct else 0.0
    timings = Counter()
    observed = {"plan": Counter(), "logical_reads": Counter()}

    def timed(function, name):
        def measured(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                timings[name] += time.perf_counter() - started

        return measured

    results = []
    with create_strategy_bundle() as bundle, ExitStack() as stack:
        for owner, method, operation, label in [
            *_archive_hooks(root, version, mode, selected, observed),
            (CanonicalDataService, "read", CanonicalDataService.read, "read"),
            (
                BacktestRuntimeBuilder,
                "build_published_runtime",
                BacktestRuntimeBuilder.build_published_runtime,
                "build_runtime",
            ),
            (EngineLoop, "run", EngineLoop.run, "engine"),
            (
                BacktestService,
                "_post_process",
                BacktestService._post_process,
                "persist",
            ),
        ]:
            stack.enter_context(patch.object(owner, method, timed(operation, label)))
        reads = stack.enter_context(count_object_reads(root))
        for repeat in range(repeats):
            timings.clear()
            observed["plan"].clear()
            observed["logical_reads"].clear()
            reads.clear()
            run_id = "canonical-benchmark-" + uuid4().hex
            parameters = _sweep_request(config["request"], repeat)
            request = BacktestCatalogRequestConfig(
                **parameters,
                run_id=run_id,
                data_catalog_identities=("canonical:" + version,),
            )
            started = time.perf_counter()
            report = bundle.strategy_facade.run_backtest_from_catalog(
                config=request,
                options=BacktestServiceOptions(
                    allow_experimental_data=True, artifact_dir=str(output)
                ),
            )
            returned = time.perf_counter()
            result = _verified_result(report, output / run_id)
            readable = time.perf_counter()
            results.append(
                {
                    "code": code,
                    "version": version,
                    "request": parameters,
                    "environment": os.environ["DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH"],
                    "mode": mode,
                    "repeat": repeat,
                    "seconds": readable - started,
                    "run_seconds": returned - started,
                    "direct_setup_seconds": setup_seconds if repeat == 0 else 0.0,
                    "result_check_seconds": readable - returned,
                    "inclusive_seconds": dict(timings),
                    "result_sha256": hashlib.sha256(
                        orjson.dumps(result, option=orjson.OPT_SORT_KEYS)
                    ).hexdigest(),
                    "read_plan_sha256": hashlib.sha256(
                        orjson.dumps(sorted(observed["plan"].items()))
                    ).hexdigest(),
                    "object_bytes": dict(sorted(reads.items())),
                    "logical_object_bytes": dict(
                        sorted(observed["logical_reads"].items())
                    ),
                    "peak_rss_native": resource.getrusage(
                        resource.RUSAGE_SELF
                    ).ru_maxrss,
                    "fills": len(report.fill_log),
                    "days": len(report.nav_series),
                    "nav": report.final_nav,
                    "dividend_events": len(
                        (result.get("dividend_statement") or {}).get("events", [])
                    ),
                    "dividend_entries": len(
                        (result.get("dividend_statement") or {}).get("entries", [])
                    ),
                }
            )
    if mode == "parquet" and selected is not None:
        canonical.verify_objects(selected)
    if _source_revision() != code:
        raise ValueError("runtime source changed during the measurement")
    return results


def _sweep_request(request: dict, repeat: int) -> dict:
    if not repeat:
        return dict(request)
    return {**request, "initial_cash": request["initial_cash"] * (1 + repeat * 0.2)}


def _validate_pair(rows: list[dict], config: dict, config_hash: str, code: str) -> None:
    first = rows[0]
    stable_fields = ("result_sha256", "read_plan_sha256", "logical_object_bytes")
    if any(
        row["code"] != code
        or row["config_sha256"] != config_hash
        or row["version"] != config["data_version_id"]
        or row["request"] != _sweep_request(config["request"], row["repeat"])
        or row["environment"] != first["environment"]
        or any(row[key] != first[key] for key in stable_fields)
        for row in rows
    ):
        raise ValueError(
            "paired runs used different code, files, queries or economic results"
        )


def _summarize(rows: list[dict], comparison: Mode) -> dict:
    ordinary, direct = (
        statistics.median(row["seconds"] for row in rows if row["mode"] == mode)
        for mode in ("ordinary", comparison)
    )
    budget = max(1.1 * direct, direct + 3)
    return {
        "ordinary_median": ordinary,
        "comparison_median": direct,
        "budget": budget,
        "within_budget": ordinary <= budget,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--comparison", choices=["parquet", "prebound"], default="parquet"
    )
    parser.add_argument("--sample", choices=["ordinary", "prebound", "parquet"])
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.pairs < 1 or args.repeats < 1:
        parser.error("pairs and repeats must be positive")
    payload = (
        sys.stdin.buffer.read()
        if args.config == Path("-")
        else args.config.read_bytes()
    )
    config = json.loads(payload)
    config_hash = hashlib.sha256(payload).hexdigest()
    if args.sample:
        print(
            json.dumps(
                [
                    {**row, "config_sha256": config_hash}
                    for row in sample(config, args.sample, args.repeats)
                ]
            )
        )
        return
    code = _source_revision()
    samples = []
    for pair in range(args.pairs):
        modes = ("ordinary", args.comparison)
        for mode in modes if pair % 2 == 0 else reversed(modes):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "scripts.evidence.canonical_run_baseline",
                    "-",
                    str(args.output),
                    "--repeats",
                    str(args.repeats),
                    "--sample",
                    mode,
                ],
                check=True,
                stdout=subprocess.PIPE,
                input=payload,
            )
            worker = json.loads(result.stdout.strip().splitlines()[-1])
            if [(row["mode"], row["repeat"]) for row in worker] != [
                (mode, repeat) for repeat in range(args.repeats)
            ]:
                raise ValueError(
                    "worker samples do not match the requested mode and sweep"
                )
            samples.extend(worker)
    for repeat in range(args.repeats):
        _validate_pair(
            [row for row in samples if row["repeat"] == repeat],
            config,
            config_hash,
            code,
        )
    cold = [row for row in samples if row["repeat"] == 0]
    warm = [row for row in samples if row["repeat"] > 0]
    with args.output.open("x") as stream:
        json.dump(
            {
                "request": config["request"],
                "version": config["data_version_id"],
                "config_sha256": config_hash,
                "system": platform.platform(),
                "logical_cpus": os.cpu_count(),
                "polars_threads": pl.thread_pool_size(),
                "rss_unit": "bytes" if sys.platform == "darwin" else "KiB",
                "comparison": args.comparison,
                "cold_process": _summarize(cold, args.comparison),
                "same_process_sweep": _summarize(warm, args.comparison)
                if warm
                else None,
                "samples": samples,
            },
            stream,
            indent=2,
        )
        stream.write("\n")


if __name__ == "__main__":
    main()
