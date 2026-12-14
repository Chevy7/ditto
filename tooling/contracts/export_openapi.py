"""Export and verify the pure, canonical, non-debug OpenAPI contract."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

from ditto_apps.openapi_contract import canonical_openapi_bytes, create_openapi_app

_DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parents[2] / "contracts/openapi/v1.json"


class SnapshotMismatchError(RuntimeError):
    """The checked-in OpenAPI snapshot is not the canonical factory export."""


def runtime_openapi_schema() -> dict[str, Any]:
    """Build the public schema without importing the runtime composition root."""
    schema = deepcopy(create_openapi_app(include_debug=False).openapi())
    if not isinstance(schema.get("paths"), dict):
        raise RuntimeError("pure OpenAPI schema has no paths object")
    return schema


def canonical_runtime_openapi_bytes() -> bytes:
    """Return the one canonical byte projection used by export and tests."""
    return canonical_openapi_bytes(runtime_openapi_schema())


def export_openapi(output_path: Path = _DEFAULT_OUTPUT_PATH) -> Path:
    """Atomically write the explicit non-debug contract without runtime setup."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = canonical_runtime_openapi_bytes()
    fd, tmp_name = tempfile.mkstemp(
        dir=output_path.parent, prefix=f".{output_path.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
        os.replace(tmp, output_path)  # noqa: PTH105
        dir_fd = os.open(
            output_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        )
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        tmp.unlink(missing_ok=True)
    return output_path


def check_snapshot(snapshot_path: Path, canonical_payload: bytes) -> None:
    """Require a snapshot to match canonical bytes without mutating it."""
    try:
        actual = snapshot_path.read_bytes()
    except FileNotFoundError as err:
        raise SnapshotMismatchError(f"missing snapshot: {snapshot_path}") from err
    if actual != canonical_payload:
        raise SnapshotMismatchError(f"snapshot mismatch: {snapshot_path}. Run --write.")


def check_runtime_snapshot(snapshot_path: Path = _DEFAULT_OUTPUT_PATH) -> None:
    """Export through a temporary file, then byte-compare the snapshot."""
    with tempfile.TemporaryDirectory(prefix="ditto-openapi-export-") as td:
        cand = Path(td) / snapshot_path.name
        export_openapi(cand)
        check_snapshot(snapshot_path, cand.read_bytes())


def main(argv: list[str] | None = None) -> int:
    """Check by default; mutate the snapshot only with explicit ``--write``."""
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    p.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT_PATH)
    a = p.parse_args(argv)
    out = a.output.resolve()
    if a.write:
        export_openapi(out)
        sys.stdout.write(f"OpenAPI snapshot updated: {out}\n")
        return 0
    try:
        check_runtime_snapshot(out)
    except SnapshotMismatchError as err:
        sys.stderr.write(f"{err}\n")
        return 1
    sys.stdout.write(f"OpenAPI snapshot is canonical: {out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
