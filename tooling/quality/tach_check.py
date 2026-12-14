"""Thin native ``tach`` wrapper with file+sibling SCC and fail-closed guards."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

from tach import errors as tach_errors
from tach import extension as tach_ext

REPO_ROOT = Path(__file__).resolve().parents[2]
_META = frozenset(".*+?[](){}^$|\\")


class TachDiagnosticRecord(NamedTuple):
    """Structured ``tach`` diagnostic entry."""

    file_path: str
    line_number: int
    code: str
    severity: str
    message: str


class TachCheckResult(NamedTuple):
    """Result of running native ``tach`` boundary, interface, and cycle checks."""

    exit_code: int
    diagnostics: tuple[TachDiagnosticRecord, ...]
    unused_dependencies: tuple[tuple[str, tuple[str, ...]], ...]
    circular_dependencies: tuple[str, ...]
    visibility_errors: tuple[str, ...]
    empty_scan: bool
    formatted_output: str


def _err(
    code: str, msg: str, cyc: tuple[str, ...] = (), vis: tuple[str, ...] = ()
) -> TachCheckResult:
    rec = (TachDiagnosticRecord("", 1, code, "error", msg),)
    return TachCheckResult(1, rec, (), cyc, vis, False, msg)


def _check_cfg(root: Path, cfg: dict[str, object]) -> None:
    roots = cfg.get("source_roots") or ["."]
    if not isinstance(roots, list):
        raise ValueError("source_roots must be a list")
    for sr in map(str, roots):
        norm, cand = sr.replace("\\", "/"), Path(sr)
        dot = norm != "." and (norm.startswith("./") or "/./" in norm)
        res = (root / cand).resolve()
        bad = dot or cand.is_absolute() or ".." in cand.parts
        if bad or not res.is_relative_to(root) or not res.is_dir():
            raise ValueError(f"Invalid source_root: {sr!r}")


def _iface_ok(tok: str, field: str, decl: set[str]) -> bool:
    if tok in decl:
        return True
    if field == "from" and _META.intersection(tok.replace(".", "")):
        try:
            return any(re.fullmatch(tok, m) for m in decl)
        except re.error:
            return False
    return False


def _check_ifaces(cfg: dict[str, object]) -> list[TachDiagnosticRecord]:
    decl: set[str] = set()
    mods = cfg.get("modules")
    for m in mods if isinstance(mods, list) else ():
        if isinstance(m, dict):
            if isinstance(ps := m.get("paths"), list):
                decl.update(map(str, ps))
            if "path" in m:
                decl.add(str(m["path"]))
    ifs = cfg.get("interfaces")
    out: list[TachDiagnosticRecord] = []
    for iface in ifs if isinstance(ifs, list) else ():
        if not isinstance(iface, dict):
            continue
        for f in ("from", "visibility"):
            vs = iface.get(f)
            for tok in map(str, vs if isinstance(vs, list) else ()):
                if not _iface_ok(tok, f, decl):
                    msg = f"Interface '{f}' references undeclared '{tok}'"
                    out.append(
                        TachDiagnosticRecord(
                            "tach.toml", 1, "UnknownInterfaceModule", "error", msg
                        )
                    )
    return out


def _sccs(g: dict[str, set[str]]) -> list[list[str]]:
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 4000))
    idx: dict[str, int] = {}
    low: dict[str, int] = {}
    stk: list[str] = []
    on_s: set[str] = set()
    out: list[list[str]] = []

    def visit(u: str) -> None:
        idx[u] = low[u] = len(idx)
        stk.append(u)
        on_s.add(u)
        for v in sorted(g.get(u, ())):
            if v not in idx:
                visit(v)
                low[u] = min(low[u], low[v])
            elif v in on_s:
                low[u] = min(low[u], idx[v])
        if low[u] == idx[u]:
            comp: list[str] = []
            while (w := stk.pop()) != u:
                on_s.discard(w)
                comp.append(w)
            on_s.discard(u)
            comp.append(u)
            if len(comp) > 1:
                out.append(sorted(comp))

    for n in sorted(set(g).union(*g.values())) if g else ():
        if n not in idx:
            visit(n)
    return sorted(out)


def _to_mod(fp: str, roots: list[str]) -> str:
    norm = fp.replace("\\", "/")
    for sr in roots:
        pref = f"{sr}/" if sr != "." else ""
        if not pref or norm.startswith(pref):
            rel = norm.removeprefix(pref)
            for sfx in ("/__init__.py", "/__init__.pyi", ".py", ".pyi"):
                if rel.endswith(sfx):
                    return rel.removesuffix(sfx).replace("/", ".")
    return norm


def _detect_cycles(
    root: Path, pcfg: tach_ext.ProjectConfig
) -> list[tuple[str, list[str]]]:
    dmap = tach_ext.DependentMap(root, pcfg, tach_ext.Direction.Dependencies)
    dmap.rebuild()
    with tempfile.TemporaryDirectory(prefix="tach-map-") as td:
        p = Path(td) / "map.json"
        dmap.write_to_file(p)
        raw: dict[str, list[str]] = json.loads(p.read_text("utf-8"))
    s_roots = [r.as_posix().rstrip("/") or "." for r in pcfg.source_roots]
    roots = sorted(s_roots, key=lambda s: (s == ".", -len(s), s))
    edges: dict[str, set[str]] = defaultdict(set)
    for src, dsts in raw.items():
        sm = _to_mod(src, roots)
        edges[sm].update(dm for d in dsts if (dm := _to_mod(d, roots)) != sm)
    found = [("file", c) for c in _sccs(edges)]
    seen = {tuple(c) for _, c in found}
    mods = set(edges).union(*edges.values()) if edges else set()
    pars = {
        ".".join(ps[:i])
        for m in mods
        if len(ps := m.split(".")) > 1
        for i in range(1, len(ps))
    }
    for par in sorted(pars):
        pref, sib = f"{par}.", defaultdict(set)
        for sm, dms in edges.items():
            if sm.startswith(pref):
                sc = f"{par}.{sm.removeprefix(pref).split('.', 1)[0]}"
                for dm in dms:
                    if dm.startswith(pref):
                        dc = f"{par}.{dm.removeprefix(pref).split('.', 1)[0]}"
                        if dc != sc:
                            sib[sc].add(dc)
        for c in _sccs(sib):
            if (k := tuple(c)) not in seen:
                seen.add(k)
                found.append(("sibling", c))
    return found


def _diag_code(item: object) -> str:
    body = (
        (item.get("Located") or item.get("Global")) if isinstance(item, dict) else None
    )
    det = body.get("details") if isinstance(body, dict) else None
    val = (
        (det.get("Code") or det.get("Configuration")) if isinstance(det, dict) else None
    )
    if isinstance(val, dict) and val:
        return str(next(iter(val)))
    return val if isinstance(val, str) else "tach-error"


def run_tach_check(
    project_root: Path = REPO_ROOT, *, config_path: Path | None = None
) -> TachCheckResult:
    """Run native ``tach`` boundary, interface, cycle, and exactness checks."""
    root = project_root.resolve()
    cfg_path = config_path.resolve() if config_path else root / "tach.toml"
    if not cfg_path.is_file():
        return _err("MissingConfig", f"Configuration file not found: {cfg_path}")
    try:
        parsed = tomllib.loads(cfg_path.read_text("utf-8"))
        _check_cfg(root, parsed)
        pcfg, _ = tach_ext.parse_project_config(cfg_path)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        return _err("InvalidConfig", str(exc))
    try:
        diags = tach_ext.check(root, pcfg, True, True)
        raw_un = tach_ext.detect_unused_dependencies(root, pcfg) if pcfg.exact else []
        cycles = _detect_cycles(root, pcfg) if pcfg.forbid_circular_dependencies else []
    except tach_errors.TachCircularDependencyError as exc:
        mods = tuple(sorted(str(p) for p in getattr(exc, "dependencies", ())))
        return _err(
            "CircularDependency", "\n".join(f"Cycle: '{m}'" for m in mods), cyc=mods
        )
    except tach_errors.TachVisibilityError as exc:
        errs = tuple(sorted(str(e) for e in getattr(exc, "visibility_errors", ())))
        return _err("VisibilityError", "\n".join(errs), vis=errs)
    pref = f"{root.as_posix().rstrip('/')}/"
    raw_j = (
        tach_ext.serialize_diagnostics_json(diags, pretty_print=False)
        if diags
        else "[]"
    )
    recs = [
        TachDiagnosticRecord(
            (d.pyfile_path() or "").replace("\\", "/").removeprefix(pref),
            d.pyline_number() or 1,
            _diag_code(it),
            "error" if (d.is_error() or d.is_configuration()) else "warning",
            d.to_string(),
        )
        for d, it in zip(diags, json.loads(raw_j), strict=True)
    ]
    empty = "NoFirstPartyImportsFound" in raw_j
    recs += _check_ifaces(parsed)
    cmods = {m for _, comp in cycles for m in comp}
    clines = [f"Circular {s} cycle: {' <-> '.join(c)}" for s, c in cycles]
    recs += [
        TachDiagnosticRecord("", 1, "CircularDependency", "error", m) for m in clines
    ]
    recs.sort()
    unused = sorted(
        (u.path, tuple(sorted(d.path for d in u.dependencies)))
        for u in raw_un
        if u.dependencies
    )
    parts = (
        [tach_ext.format_diagnostics(diagnostics=diags).replace(pref, "")]
        if diags
        else []
    )
    parts += [
        f"tach.toml: {r.message}" for r in recs if r.code == "UnknownInterfaceModule"
    ]
    parts += clines
    if unused:
        parts.append(
            "Unused Dependencies:\n"
            + "\n".join(f"  '{m}': {list(ds)}" for m, ds in unused)
        )
    if empty:
        parts.append("FAIL-CLOSED: NoFirstPartyImportsFound; verify source_roots.")
    fail = any(r.severity == "error" for r in recs) or bool(unused or cmods) or empty
    return TachCheckResult(
        int(fail),
        tuple(recs),
        tuple(unused),
        tuple(sorted(cmods)),
        (),
        empty,
        "\n".join(parts).strip(),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for native ``tach`` architecture checks."""
    p = argparse.ArgumentParser(prog="python -m tooling.quality.tach_check")
    p.add_argument("--root", type=Path, default=REPO_ROOT)
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--output", choices=("text", "json"), default="text")
    a = p.parse_args(argv)
    res = run_tach_check(a.root, config_path=a.config)
    if a.output == "json":
        un = [
            {"module": m, "dependencies": list(ds)} for m, ds in res.unused_dependencies
        ]
        data = {
            **res._asdict(),
            "diagnostics": [r._asdict() for r in res.diagnostics],
            "unused_dependencies": un,
        }
        data.pop("formatted_output", None)
        print(json.dumps(data, indent=2, ensure_ascii=False))
    elif out := res.formatted_output or (
        "All modules validated." if not res.exit_code else ""
    ):
        print(out, file=sys.stderr)
    return res.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
