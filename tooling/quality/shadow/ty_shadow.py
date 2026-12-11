"""Track 1: Astral `ty` shadow type-checking parity and fault-probe evaluator."""

from __future__ import annotations

import json
import tempfile
import tomllib
from dataclasses import asdict
from pathlib import Path
from typing import Any

from tooling.quality.shadow.common import (
    REPO_ROOT,
    SCHEMA_VERSION,
    SHADOW_DIR,
    CommandSummary,
    Diagnostic,
    FaultProbeResult,
    ToolPin,
    TrackReport,
    compute_speedup,
    diff_diagnostics,
    excerpt_stderr,
    git_head_sha,
    host_platform_label,
    load_pins,
    normalize_rel_path,
    run_timed,
    utc_now_iso,
)

TY_SHADOW_CONFIG = SHADOW_DIR / "ty.shadow.toml"
PYRIGHT_TESTS_CONFIG_REL = "pyright.tests.json"
_TYPINGS_KEYWORDS = ("typings/", "dishka", "opentelemetry", "annotationlib")


def load_test_roots(root: Path) -> list[str]:
    """Read the authoritative literal test root list from pyright.tests.json."""
    config_path = root / PYRIGHT_TESTS_CONFIG_REL
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    include = payload.get("include", [])
    return [str(entry) for entry in include]


def parse_basedpyright_json(
    raw_stdout: str, root: Path
) -> tuple[list[Diagnostic], bool]:
    """Parse `basedpyright --outputjson` stdout; return `(diagnostics, valid_json)`."""
    text = raw_stdout.strip()
    if not text:
        return [], False
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return [], False
    if not isinstance(payload, dict) or not isinstance(
        payload.get("generalDiagnostics"), list
    ):
        return [], False
    diagnostics: list[Diagnostic] = []
    for item in payload["generalDiagnostics"]:
        if not isinstance(item, dict):
            continue
        rng = item.get("range", {})
        start = rng.get("start", {}) if isinstance(rng, dict) else {}
        diagnostics.append(
            Diagnostic(
                path=normalize_rel_path(str(item.get("file", "")), root),
                line=int(start.get("line", 0)) + 1,
                column=int(start.get("character", 0)) + 1,
                code=str(item.get("rule", "pyright")),
                severity=str(item.get("severity", "error")).lower(),
                message=str(item.get("message", "")).strip(),
            )
        )
    return diagnostics, True


def parse_ty_gitlab_json(raw_stdout: str, root: Path) -> tuple[list[Diagnostic], bool]:
    """Parse `ty check --output-format gitlab` JSON; return `(diagnostics, valid)`."""
    text = raw_stdout.strip()
    if not text:
        return [], False
    try:
        items = json.loads(text)
    except json.JSONDecodeError:
        return [], False
    if not isinstance(items, list):
        return [], False
    diagnostics: list[Diagnostic] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        loc = item.get("location", {})
        lines_obj = loc.get("lines", {}) if isinstance(loc, dict) else {}
        positions = loc.get("positions", {}) if isinstance(loc, dict) else {}
        begin = positions.get("begin", {}) if isinstance(positions, dict) else {}
        line_num = int(lines_obj.get("begin", begin.get("line", 1)) or 1)
        col_num = int(begin.get("column", 1) or 1)
        raw_sev = str(item.get("severity", "major")).lower()
        severity = "warning" if raw_sev in {"minor", "info"} else "error"
        diagnostics.append(
            Diagnostic(
                path=normalize_rel_path(str(loc.get("path", "")), root),
                line=line_num,
                column=col_num,
                code=str(item.get("check_name", "ty")),
                severity=severity,
                message=str(item.get("description", "")).strip(),
            )
        )
    return diagnostics, True


def _ty_base_command(pin: ToolPin) -> list[str]:
    return [
        "uvx",
        "--from",
        f"{pin.package}=={pin.version}",
        "--no-build",
        pin.binary,
        "check",
    ]


def _write_tests_ty_config(tmp_dir: Path, root: Path) -> Path:
    """Create temporary relaxed ty config mirroring pyright.tests.json."""
    prod_cfg = tomllib.loads(TY_SHADOW_CONFIG.read_text(encoding="utf-8"))
    rel_paths = prod_cfg.get("environment", {}).get("extra-paths", [])
    extra_paths = [str((root / str(rel)).as_posix()) for rel in rel_paths]
    quoted = ",\n".join(f'  "{p}"' for p in extra_paths)
    # Mirrors pyright.tests.json reportUnnecessaryTypeIgnoreComment = "none".
    content = "\n".join(
        [
            "[environment]",
            'python-version = "3.13"',
            'python-platform = "all"',
            f"extra-paths = [\n{quoted}\n]",
            "",
            "[rules]",
            'unused-ignore-comment = "ignore"',
            'unused-type-ignore-comment = "ignore"',
            "",
        ]
    )
    cfg_path = tmp_dir / "ty.shadow.tests.toml"
    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


def _find_typings_diagnostics(diagnostics: list[Diagnostic]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for diag in diagnostics:
        haystack = f"{diag.path} {diag.message}".lower()
        if any(keyword in haystack for keyword in _TYPINGS_KEYWORDS):
            hits.append(asdict(diag))
    return hits[:20]


_SYNTHETIC_PROBES: tuple[tuple[str, str, bool, str], ...] = (
    (
        "protocol_mismatch",
        "Protocol structural mismatch (missing method / wrong signature)",
        True,
        "\n".join(
            [
                "from typing import Protocol",
                "",
                "class PriceSource(Protocol):",
                "    def close(self, symbol: str) -> float: ...",
                "",
                "class BadSource:",
                "    def close(self, symbol: int) -> str:",
                "        return str(symbol)",
                "",
                "def read_price(src: PriceSource) -> float:",
                "    return src.close('000001.SZ')",
                "",
                "_ = read_price(BadSource())",
                "",
            ]
        ),
    ),
    (
        "strict_none_narrowing",
        "Strict Optional/None narrowing before arithmetic/attribute access",
        True,
        "\n".join(
            [
                "from decimal import Decimal",
                "",
                "def double_amount(value: Decimal | None) -> Decimal:",
                "    return value * Decimal('2')",
                "",
            ]
        ),
    ),
    (
        "strict_generic_invariance",
        "Mutable generic invariance (list[int] passed to list[int | float])",
        True,
        "\n".join(
            [
                "def append_float(items: list[int | float]) -> int:",
                "    items.append(1.5)",
                "    return len(items)",
                "",
                "ints: list[int] = [1, 2]",
                "_ = append_float(ints)",
                "",
            ]
        ),
    ),
    (
        "tooling_type_error",
        "Tooling-tier argument type mismatch",
        True,
        "\n".join(
            [
                "def format_ratio(numerator: int, denominator: int) -> float:",
                "    return numerator / denominator",
                "",
                "_ = format_ratio('10', 2)",
                "",
            ]
        ),
    ),
    (
        "unused_type_ignore",
        "Unnecessary `# type: ignore` comment detection",
        True,
        "x: int = 1  # type: ignore\n",
    ),
    (
        "implicit_string_concat",
        "Implicit adjacent string concat parity audit (Ruff ISC002 handoff)",
        False,
        "ITEMS: tuple[str, ...] = (\n    'alpha'\n    'beta',\n)\n",
    ),
)


def _probe_errors(diags: list[Diagnostic], probe_name: str) -> list[Diagnostic]:
    return [d for d in diags if d.severity == "error" and d.path.endswith(probe_name)]


def _run_single_ty_probe(
    probe_id: str,
    description: str,
    expected_catch: bool,
    source: str,
    *,
    root: Path,
    pin: ToolPin,
    tmp_dir: Path,
) -> FaultProbeResult:
    probe_dir = tmp_dir / probe_id
    probe_dir.mkdir(parents=True, exist_ok=True)
    probe_file = probe_dir / "probe.py"
    probe_file.write_text(source, encoding="utf-8")

    pyright_cfg = probe_dir / "pyrightconfig.json"
    pyright_cfg.write_text(
        json.dumps(
            {
                "pythonVersion": "3.13",
                "venvPath": str(root),
                "venv": ".venv",
                "typeCheckingMode": "strict",
                "reportUnnecessaryTypeIgnoreComment": "error",
                "reportImplicitStringConcatenation": "error",
                "include": [str(probe_file)],
            }
        ),
        encoding="utf-8",
    )
    ty_cfg = probe_dir / "ty.toml"
    ty_cfg.write_text(
        "\n".join(
            [
                "[environment]",
                'python-version = "3.13"',
                "[rules]",
                'unused-ignore-comment = "error"',
                'unused-type-ignore-comment = "error"',
                'possibly-unresolved-reference = "error"',
                'redundant-cast = "error"',
                'missing-type-argument = "error"',
                "",
            ]
        ),
        encoding="utf-8",
    )

    base_rc, _, base_out, _ = run_timed(
        [
            "uv",
            "run",
            "--no-sync",
            "basedpyright",
            "--project",
            str(pyright_cfg),
            "--outputjson",
        ],
        cwd=root,
        timeout=60,
    )
    base_diags, base_valid = parse_basedpyright_json(base_out, probe_dir)
    base_errors = _probe_errors(base_diags, "probe.py")
    base_caught = base_valid and base_rc in {0, 1} and bool(base_errors)

    cand_rc, _, cand_out, cand_err = run_timed(
        [
            *_ty_base_command(pin),
            "--python",
            str(root / ".venv"),
            "--config-file",
            str(ty_cfg),
            "--output-format",
            "gitlab",
            str(probe_file),
        ],
        cwd=root,
        timeout=60,
    )
    cand_diags, cand_valid = parse_ty_gitlab_json(cand_out, probe_dir)
    cand_errors = _probe_errors(cand_diags, "probe.py")
    cand_tool_failed = (not cand_valid) or (cand_rc not in {0, 1})
    cand_caught = (not cand_tool_failed) and bool(cand_errors)
    cand_code = cand_errors[0].code if cand_errors else ""

    if cand_tool_failed:
        passed = False
        note = f"ty tool_error (rc={cand_rc}): {excerpt_stderr(cand_err, 160)}"
    elif expected_catch:
        passed = base_caught and cand_caught
        note = "" if passed else f"baseline={base_caught}, ty={cand_caught}"
    else:
        passed = base_caught
        note = (
            "ty also flags implicit string concatenation"
            if cand_caught
            else "ty does NOT flag implicit string concat; enable Ruff ISC in Phase 5B"
        )

    return FaultProbeResult(
        id=probe_id,
        description=description,
        baseline_caught=base_caught,
        candidate_caught=cand_caught,
        candidate_code=cand_code,
        expected_candidate_catch=expected_catch,
        passed=passed,
        notes=note,
    )


def _is_tier_tool_error(
    base_rc: int,
    base_valid: bool,
    base_diags: list[Diagnostic],
    cand_rc: int,
    cand_valid: bool,
    cand_diags: list[Diagnostic],
) -> bool:
    base_broken = (
        (not base_valid) or (base_rc not in {0, 1}) or (base_rc != 0 and not base_diags)
    )
    cand_broken = (
        (not cand_valid) or (cand_rc not in {0, 1}) or (cand_rc != 0 and not cand_diags)
    )
    return base_broken or cand_broken


def run_ty_shadow(
    *,
    root: Path = REPO_ROOT,
    include_fault_probes: bool = True,
) -> TrackReport:
    """Execute Astral `ty` shadow parity evaluation against `basedpyright`."""
    pin = load_pins()["ty"]
    test_roots = load_test_roots(root)
    notes: list[str] = []

    prod_base_cmd = [
        "uv",
        "run",
        "--no-sync",
        "basedpyright",
        "--warnings",
        "--outputjson",
    ]
    pb_rc, pb_ms, pb_out, pb_err = run_timed(prod_base_cmd, cwd=root, timeout=300)
    prod_base_diags, pb_valid = parse_basedpyright_json(pb_out, root)

    tests_base_cmd = [
        "uv",
        "run",
        "--no-sync",
        "basedpyright",
        "--project",
        PYRIGHT_TESTS_CONFIG_REL,
        "--outputjson",
    ]
    tb_rc, tb_ms, tb_out, tb_err = run_timed(tests_base_cmd, cwd=root, timeout=300)
    tests_base_diags, tb_valid = parse_basedpyright_json(tb_out, root)

    prod_cand_cmd = [
        *_ty_base_command(pin),
        "--python",
        str(root / ".venv"),
        "--config-file",
        str(TY_SHADOW_CONFIG),
        "--output-format",
        "gitlab",
    ]
    pc_rc, pc_ms, pc_out, pc_err = run_timed(prod_cand_cmd, cwd=root, timeout=300)
    prod_cand_diags, pc_valid = parse_ty_gitlab_json(pc_out, root)
    prod_tool_error = _is_tier_tool_error(
        pb_rc, pb_valid, prod_base_diags, pc_rc, pc_valid, prod_cand_diags
    )

    with tempfile.TemporaryDirectory(prefix="ditto-ty-shadow-") as tmp_str:
        tmp_dir = Path(tmp_str)
        tests_ty_cfg = _write_tests_ty_config(tmp_dir, root)
        tests_cand_cmd = [
            *_ty_base_command(pin),
            "--python",
            str(root / ".venv"),
            "--config-file",
            str(tests_ty_cfg),
            "--output-format",
            "gitlab",
            *test_roots,
        ]
        tc_rc, tc_ms, tc_out, tc_err = run_timed(tests_cand_cmd, cwd=root, timeout=300)
        tests_cand_diags, tc_valid = parse_ty_gitlab_json(tc_out, root)
        tests_tool_error = _is_tier_tool_error(
            tb_rc, tb_valid, tests_base_diags, tc_rc, tc_valid, tests_cand_diags
        )

        probe_results: list[FaultProbeResult] = []
        if include_fault_probes:
            for probe_id, desc, expected, source in _SYNTHETIC_PROBES:
                probe_results.append(
                    _run_single_ty_probe(
                        probe_id,
                        desc,
                        expected,
                        source,
                        root=root,
                        pin=pin,
                        tmp_dir=tmp_dir,
                    )
                )

    all_base_diags = [*prod_base_diags, *tests_base_diags]
    all_cand_diags = [*prod_cand_diags, *tests_cand_diags]
    tool_error = prod_tool_error or tests_tool_error

    prod_parity = diff_diagnostics(
        prod_base_diags, prod_cand_diags, candidate_tool_error=prod_tool_error
    )
    tests_parity = diff_diagnostics(
        tests_base_diags, tests_cand_diags, candidate_tool_error=tests_tool_error
    )
    overall_parity = diff_diagnostics(
        all_base_diags, all_cand_diags, candidate_tool_error=tool_error
    )

    typings_hits = _find_typings_diagnostics(all_cand_diags)
    if typings_hits:
        notes.append(
            f"ty reported {len(typings_hits)} diagnostics referencing typings/ stubs "
            + "(inspect extra.typings_diagnostics before Phase 5B)."
        )
    else:
        notes.append(
            "typings/ stubs (dishka, opentelemetry, annotationlib): 0 ty diagnostics."
        )

    for probe in probe_results:
        if not probe.expected_candidate_catch and probe.notes:
            notes.append(f"[{probe.id}] {probe.notes}")

    total_base_ms = pb_ms + tb_ms
    total_cand_ms = pc_ms + tc_ms

    baseline_summary = CommandSummary(
        command="basedpyright (prod + tests)",
        exit_code=pb_rc or tb_rc,
        duration_ms=total_base_ms,
        diagnostic_count=len(all_base_diags),
        error_count=sum(1 for d in all_base_diags if d.severity == "error"),
        warning_count=sum(1 for d in all_base_diags if d.severity == "warning"),
        stderr_excerpt=excerpt_stderr(f"{pb_err}\n{tb_err}"),
    )
    candidate_summary = CommandSummary(
        command=f"ty {pin.version} (prod + tests)",
        exit_code=pc_rc or tc_rc,
        duration_ms=total_cand_ms,
        diagnostic_count=len(all_cand_diags),
        error_count=sum(1 for d in all_cand_diags if d.severity == "error"),
        warning_count=sum(1 for d in all_cand_diags if d.severity == "warning"),
        stderr_excerpt=excerpt_stderr(f"{pc_err}\n{tc_err}"),
    )

    return TrackReport(
        schema_version=SCHEMA_VERSION,
        track="ty",
        commit_sha=git_head_sha(root),
        timestamp_utc=utc_now_iso(),
        platform=host_platform_label(),
        tool_pin=asdict(pin),
        baseline=asdict(baseline_summary),
        candidate=asdict(candidate_summary),
        speedup_ratio=compute_speedup(total_base_ms, total_cand_ms),
        parity=asdict(overall_parity),
        fault_probes=[asdict(p) for p in probe_results],
        extra={
            "prod_tier": {
                "baseline_ms": pb_ms,
                "candidate_ms": pc_ms,
                "parity": asdict(prod_parity),
            },
            "tests_tier": {
                "root_count": len(test_roots),
                "baseline_ms": tb_ms,
                "candidate_ms": tc_ms,
                "parity": asdict(tests_parity),
            },
            "typings_diagnostics": typings_hits,
        },
        notes=notes,
    )
