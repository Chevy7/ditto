"""Pair ordinary catalog runs with runs over the same preselected Parquet manifest.

Run only against a disposable copy of a prepared runtime. Both paths execute the
same data integrity, revocation, PIT, feature, execution and persistence checks.
Each sample uses a new process and saves its own real backtest report.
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
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_backtest._account_checkpoint import BacktestAccountStateSnapshot
from ditto_backtest._statistics_types import BacktestReport
from ditto_backtest.engine import EngineLoop
from ditto_data.services.canonical_data import CanonicalDataService
from tooling.release.environment_identity import environment_identity


def _source_revision() -> str:
    paths = [
        ":(glob)packages/*/src/**",
        "apps/backend/src",
        "scripts/evidence/canonical_run_baseline.py",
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


def _configure_state(config: dict) -> tuple[Path, str]:
    state = Path(config["state_copy"]).resolve()
    repo = Path.cwd()
    root = state / "canonical"
    if state == (repo / "data").resolve() or not (root / "catalog.sqlite").is_file():
        raise ValueError("select a prepared disposable state copy")
    code = _source_revision()
    os.environ.update(
        ENVIRONMENT="development",
        DITTO_CONFIG_ROOT=str(repo),
        DITTO_STATE_ROOT=str(state),
        DITTO_CACHE_ROOT=str(state / "cache"),
        SQLITE_PATH=str(state / "metadata/metadata.sqlite"),
        LOG_DIR=str(state / "logs"),
        PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
        OTEL_SDK_DISABLED="true",
        DITTO_RESEARCH_CODE_VERSION=code,
        DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=environment_identity(
            repo, platform=f"{sys.platform}/{platform.machine()}"
        ),
    )
    return state, code


def sample(config: dict, direct: bool) -> dict:
    state, code = _configure_state(config)
    root = state / "canonical"
    version = config["data_version_id"]
    run_id = "canonical-benchmark-" + uuid4().hex
    request = BacktestCatalogRequestConfig(
        **config["request"],
        run_id=run_id,
        data_catalog_identities=("canonical:" + version,),
    )
    timings = Counter()
    reads = Counter()
    selected = CanonicalDataService(root).bind(version) if direct else None
    original_bind = CanonicalDataService.bind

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
            or scope_key
            not in (
                None,
                selected.manifest.inputs.scope_key,
            )
        ):
            raise ValueError("baseline requested a different publication")
        service.assert_usable(version)
        return selected

    def timed(function, name):
        def measured(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                timings[name] += time.perf_counter() - started

        return measured

    original_read = Path.read_bytes

    def read_bytes(path):
        payload = original_read(path)
        if path.parent == root / "objects":
            reads[path.name] += len(payload)
        return payload

    output = state / "benchmark-results"
    with create_strategy_bundle() as bundle, ExitStack() as stack:
        for owner, method, operation, label in [
            (CanonicalDataService, "bind", bind, "bind"),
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
        stack.enter_context(patch.object(Path, "read_bytes", read_bytes))
        started = time.perf_counter()
        report = bundle.strategy_facade.run_backtest_from_catalog(
            config=request,
            options=BacktestServiceOptions(
                allow_experimental_data=True, artifact_dir=str(output)
            ),
        )
        elapsed = time.perf_counter() - started
    result = _verified_result(report, output / run_id)
    if _source_revision() != code:
        raise ValueError("runtime source changed during the measurement")
    return {
        "code": code,
        "version": version,
        "request": config["request"],
        "environment": os.environ["DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH"],
        "dividend_events": len(
            (result.get("dividend_statement") or {}).get("events", [])
        ),
        "dividend_entries": len(
            (result.get("dividend_statement") or {}).get("entries", [])
        ),
        "prebound": direct,
        "seconds": elapsed,
        "inclusive_seconds": dict(timings),
        "result_sha256": hashlib.sha256(
            orjson.dumps(result, option=orjson.OPT_SORT_KEYS)
        ).hexdigest(),
        "object_bytes": dict(sorted(reads.items())),
        "peak_rss_native": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "fills": len(report.fill_log),
        "days": len(report.nav_series),
        "nav": report.final_nav,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sample", choices=["ordinary", "prebound"])
    args = parser.parse_args()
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
                {
                    **sample(config, direct=args.sample == "prebound"),
                    "config_sha256": config_hash,
                }
            )
        )
        return
    code = _source_revision()
    samples = []
    for repeat in range(5):
        modes = ["ordinary", "prebound"]
        for mode in modes if repeat % 2 == 0 else reversed(modes):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "scripts.evidence.canonical_run_baseline",
                    "-",
                    str(args.output),
                    "--sample",
                    mode,
                ],
                check=True,
                stdout=subprocess.PIPE,
                input=payload,
            )
            samples.append(json.loads(result.stdout.strip().splitlines()[-1]))
    if len({entry["result_sha256"] for entry in samples}) != 1 or any(
        row["code"] != code
        or row["config_sha256"] != config_hash
        or row["version"] != config["data_version_id"]
        or row["request"] != config["request"]
        or row["environment"] != samples[0]["environment"]
        or row["object_bytes"] != samples[0]["object_bytes"]
        for row in samples
    ):
        raise ValueError("paired runs used different code, files or economic results")
    ordinary, prebound = (
        statistics.median(row["seconds"] for row in samples if row["prebound"] == mode)
        for mode in (False, True)
    )
    budget = max(1.1 * prebound, prebound + 3)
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
                "ordinary_median": ordinary,
                "prebound_median": prebound,
                "budget": budget,
                "within_budget": ordinary <= budget,
                "samples": samples,
            },
            stream,
            indent=2,
        )
        stream.write("\n")


if __name__ == "__main__":
    main()
