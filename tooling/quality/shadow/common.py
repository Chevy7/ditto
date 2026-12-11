"""Shared pure-stdlib helpers for Phase 5A native toolchain shadow evaluation."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SHADOW_DIR = Path(__file__).resolve().parent
REPO_ROOT = SHADOW_DIR.parents[2]
PINS_PATH = SHADOW_DIR / "pins.json"

_EXACT_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[.-][0-9A-Za-z.-]+)?$")
_DIAGNOSTIC_SAMPLE_LIMIT = 50
_PORCELAIN_PREFIX_LEN = 3


@dataclass(frozen=True)
class ToolPin:
    """Exact immutable pin for an ephemeral shadow evaluation tool."""

    name: str
    package: str
    version: str
    binary: str
    runner: str
    registry: str | None = None


@dataclass(frozen=True)
class Diagnostic:
    """Normalized static-analysis diagnostic used for cross-tool parity diffing."""

    path: str
    line: int
    column: int
    code: str
    severity: str
    message: str


@dataclass(frozen=True)
class CommandSummary:
    """Execution telemetry for one baseline or candidate command."""

    command: str
    exit_code: int
    duration_ms: int
    diagnostic_count: int
    error_count: int = 0
    warning_count: int = 0
    stderr_excerpt: str = ""


@dataclass(frozen=True)
class ParitySummary:
    """Comparison summary between baseline and candidate diagnostics."""

    status: str
    matched_count: int
    candidate_only_count: int
    baseline_only_count: int
    candidate_only_extra: list[dict[str, Any]] = field(default_factory=list)
    baseline_only_missed: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class FaultProbeResult:
    """Outcome of a single synthetic fault-injection check."""

    id: str
    description: str
    baseline_caught: bool
    candidate_caught: bool
    candidate_code: str
    expected_candidate_catch: bool
    passed: bool
    notes: str = ""


@dataclass(frozen=True)
class TrackReport:
    """Canonical JSON report emitted by every Phase 5A shadow track."""

    schema_version: int
    track: str
    commit_sha: str
    timestamp_utc: str
    platform: str
    tool_pin: dict[str, Any]
    baseline: dict[str, Any]
    candidate: dict[str, Any]
    speedup_ratio: float | None
    parity: dict[str, Any]
    fault_probes: list[dict[str, Any]]
    extra: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize report to a JSON-compatible dictionary."""
        return asdict(self)


def is_exact_pin_version(version: str) -> bool:
    """Return True only for exact non-floating semver/CalVer version strings."""
    return bool(_EXACT_VERSION_RE.fullmatch(version.strip()))


def load_pins(pins_path: Path = PINS_PATH) -> dict[str, ToolPin]:
    """Load and validate exact tool version pins from pins.json."""
    raw = json.loads(pins_path.read_text(encoding="utf-8"))
    tools_raw = raw.get("tools", {})
    if not isinstance(tools_raw, dict):
        msg = f"Invalid pins manifest: expected 'tools' mapping in {pins_path}"
        raise ValueError(msg)
    pins: dict[str, ToolPin] = {}
    for name, entry in tools_raw.items():
        if not isinstance(entry, dict):
            msg = f"Invalid pin entry for {name} in {pins_path}"
            raise ValueError(msg)
        version = str(entry.get("version", "")).strip()
        if not is_exact_pin_version(version):
            msg = f"Tool '{name}' version must be an exact pin, got: {version!r}"
            raise ValueError(msg)
        pins[str(name)] = ToolPin(
            name=str(name),
            package=str(entry["package"]),
            version=version,
            binary=str(entry["binary"]),
            runner=str(entry["runner"]),
            registry=str(entry["registry"]) if entry.get("registry") else None,
        )
    return pins


def normalize_rel_path(raw_path: str, root: Path) -> str:
    """Normalize an absolute or relative diagnostic path to POSIX repo-relative."""
    text = raw_path.strip().replace("\\", "/")
    if not text:
        return ""
    candidate = Path(text)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return candidate.as_posix()
    return text.removeprefix("./")


def resolve_executable(executable: str) -> str:
    """Resolve bare executable names to full paths to satisfy static hygiene."""
    if "/" in executable or "\\" in executable:
        return executable
    return shutil.which(executable) or executable


def _decode_stream(value: str | bytes | None, fallback: str = "") -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return fallback


def run_timed(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: int = 300,
) -> tuple[int, int, str, str]:
    """Run a subprocess with wall-clock timing and clean timeout handling."""
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    resolved_cmd = [resolve_executable(cmd[0]), *cmd[1:]] if cmd else []
    start = time.perf_counter()
    try:
        completed = subprocess.run(  # noqa: S603 - pinned shadow evaluation commands with explicit argv
            resolved_cmd,
            cwd=cwd,
            env=merged_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return 127, elapsed_ms, "", str(exc)
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        stdout = _decode_stream(exc.stdout)
        stderr = _decode_stream(exc.stderr, fallback=f"Timed out after {timeout}s")
        return 124, elapsed_ms, stdout, stderr
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    return completed.returncode, elapsed_ms, completed.stdout, completed.stderr


def compute_speedup(baseline_ms: int, candidate_ms: int) -> float | None:
    """Compute baseline / candidate speedup rounded to 2 decimals."""
    if baseline_ms <= 0 or candidate_ms <= 0:
        return None
    return round(baseline_ms / candidate_ms, 2)


def diff_diagnostics(
    baseline: list[Diagnostic],
    candidate: list[Diagnostic],
    *,
    sample_limit: int = _DIAGNOSTIC_SAMPLE_LIMIT,
    candidate_tool_error: bool = False,
) -> ParitySummary:
    """Compare diagnostics by multiset `(path, line, severity)` with count parity."""
    if candidate_tool_error:
        return ParitySummary(
            status="tool_error",
            matched_count=0,
            candidate_only_count=len(candidate),
            baseline_only_count=len(baseline),
            candidate_only_extra=[asdict(d) for d in candidate[:sample_limit]],
            baseline_only_missed=[asdict(d) for d in baseline[:sample_limit]],
        )

    base_remaining = Counter((d.path, d.line, d.severity) for d in baseline)
    cand_only: list[Diagnostic] = []
    matched_count = 0
    for diag in candidate:
        key = (diag.path, diag.line, diag.severity)
        if base_remaining[key] > 0:
            base_remaining[key] -= 1
            matched_count += 1
        else:
            cand_only.append(diag)

    cand_remaining = Counter((d.path, d.line, d.severity) for d in candidate)
    base_only: list[Diagnostic] = []
    for diag in baseline:
        key = (diag.path, diag.line, diag.severity)
        if cand_remaining[key] > 0:
            cand_remaining[key] -= 1
        else:
            base_only.append(diag)

    status = "pass" if not cand_only and not base_only else "drift"
    return ParitySummary(
        status=status,
        matched_count=matched_count,
        candidate_only_count=len(cand_only),
        baseline_only_count=len(base_only),
        candidate_only_extra=[asdict(d) for d in cand_only[:sample_limit]],
        baseline_only_missed=[asdict(d) for d in base_only[:sample_limit]],
    )


def git_head_sha(root: Path) -> str:
    """Return current git HEAD SHA or 'unknown' outside a git tree."""
    rc, _, stdout, _ = run_timed(["git", "rev-parse", "HEAD"], cwd=root, timeout=15)
    return stdout.strip() if rc == 0 and stdout.strip() else "unknown"


def git_dirty_paths(root: Path) -> set[str]:
    """Return all dirty/untracked paths reported by `git status --porcelain`."""
    rc, _, stdout, _ = run_timed(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=root,
        timeout=15,
    )
    if rc != 0:
        return set()
    return {
        line[_PORCELAIN_PREFIX_LEN:].strip()
        for line in stdout.splitlines()
        if len(line) > _PORCELAIN_PREFIX_LEN
    }


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def host_platform_label() -> str:
    """Return concise OS-architecture label for telemetry reports."""
    return f"{platform.system()}-{platform.machine()}"


def excerpt_stderr(stderr: str, max_chars: int = 400) -> str:
    """Truncate stderr output to a bounded diagnostic excerpt."""
    text = stderr.strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


def render_markdown_summary(reports: list[TrackReport]) -> str:
    """Render deterministic Markdown summary table for GitHub Step Summary."""
    header_row = (
        "| Track | Tool Pin | Baseline (ms) | Candidate (ms) "
        + "| Speedup | Parity | Extra / Missed | Fault Probes |"
    )
    lines = [
        "## Toolchain Shadow Benchmark Summary (Phase 5A / local-180)",
        "",
        header_row,
        "|---|---|---:|---:|---:|---|---|---|",
    ]
    for report in reports:
        pin = report.tool_pin
        pin_label = f"`{pin.get('package')}=={pin.get('version')}`"
        base_ms = report.baseline.get("duration_ms", 0)
        cand_ms = report.candidate.get("duration_ms", 0)
        speedup = (
            f"{report.speedup_ratio:.2f}x"
            if isinstance(report.speedup_ratio, (int, float))
            else "n/a"
        )
        parity = report.parity
        parity_status = str(parity.get("status", "unknown"))
        extra_cnt = int(parity.get("candidate_only_count", 0))
        missed_cnt = int(parity.get("baseline_only_count", 0))
        probes = report.fault_probes
        if probes:
            passed = sum(1 for p in probes if p.get("passed"))
            probe_label = f"{passed}/{len(probes)}"
        else:
            probe_label = "skipped"
        lines.append(
            f"| `{report.track}` | {pin_label} | {base_ms} | {cand_ms} | "
            + f"{speedup} | `{parity_status}` | +{extra_cnt} / -{missed_cnt} "
            + f"| {probe_label} |"
        )

    for report in reports:
        if report.notes:
            lines.append("")
            lines.append(f"### Notes (`{report.track}`)")
            for note in report.notes:
                lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)
