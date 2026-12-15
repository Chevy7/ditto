"""Single-worker, spawn-safe Ditto API server entrypoint."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence

from granian.cli import entrypoint as granian_entrypoint

from ditto_apps.registry.infra.config import preload_runtime_secrets

_SINGLE_WORKER_ERROR = (
    "Ditto requires single-worker mode (--workers 1) to prevent SQLite and "
    "embedded scheduler contention."
)


def _validate_single_worker(
    argv: Sequence[str],
    environ: Mapping[str, str],
) -> None:
    """Reject ``--workers != 1`` or ``GRANIAN_WORKERS != 1`` fail-closed."""
    cli_workers: str | None = None
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            break
        if arg == "--workers":
            if idx + 1 >= len(argv):
                sys.stderr.write(f"{_SINGLE_WORKER_ERROR}\n")
                raise SystemExit(2)
            cli_workers = argv[idx + 1]
            idx += 2
            continue
        if arg.startswith("--workers="):
            cli_workers = arg.split("=", 1)[1]
        idx += 1

    raw_workers = (
        cli_workers
        if cli_workers is not None
        else environ.get("GRANIAN_WORKERS", "").strip() or "1"
    )
    try:
        workers = int(raw_workers)
    except ValueError as exc:
        sys.stderr.write(f"{_SINGLE_WORKER_ERROR}\n")
        raise SystemExit(2) from exc
    if workers != 1:
        sys.stderr.write(f"{_SINGLE_WORKER_ERROR}\n")
        raise SystemExit(2)


def main() -> None:
    """Validate single-worker mode, preload Keychain secrets, and start Granian."""
    _validate_single_worker(sys.argv[1:], os.environ)
    preload_runtime_secrets()
    granian_entrypoint()


if __name__ == "__main__":  # pragma: no cover - exercised by process smoke tests
    main()
