"""Command policy, write-target extraction, and diff classification (Py3.9+ stdlib)."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tooling.agent_harness.lease import generator_write_targets, protected_resources

GIT_TIMEOUT_SECONDS, _MIN_PKG_TEST_PARTS = 0.5, 3
_PIP_RE = re.compile(r"^pip(?:\d+(?:\.\d+)*)?$")
_PY_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=.*")
_HEREDOC_RE = re.compile(
    r"(<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?[^\n]*)\n(?:.*?\n)?[ \t]*\2(?=\n|$)", re.DOTALL
)
_UV_VAL_OPTS = frozenset(
    {"-C", "--directory", "--project", "--python", "--config-file", "--cache-dir"}
)
_PATCH_RE = re.compile(
    r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to):\s*(.+)$", re.MULTILINE
)
_WEB_EXTS = frozenset({".ts", ".tsx", ".js", ".mjs", ".css", ".json"})
_WEB_SKIP = frozenset({"apps/web/src/routeTree.gen.ts", "apps/web/src/types/api.d.ts"})
_WEB_SKIP_PREF = tuple(
    f"apps/web/{p}" for p in ("src/api/generated/", "dist/", "node_modules/")
)


def _csv(text: str, pref: str = "", sfx: str = "") -> tuple[str, ...]:
    return tuple(f"{pref}{item}{sfx}" for item in text.split(","))


_PY_MUT = {
    "pixi": frozenset(_csv("add,install,lock,remove,run,update,upgrade")),
    "poetry": frozenset(_csv("add,remove,install,update")),
    "conda": frozenset(_csv("install,create,remove,update")),
    "mamba": frozenset(_csv("install,create,remove,update")),
}
_JS_MUT = frozenset(_csv("add,ci,dlx,exec,install,remove,rm,uninstall,update,upgrade"))


_D_APP = "packages/application/src/ditto_application/"
_D_API = "apps/backend/src/ditto_apps/"
_ROOT_GATE_PATHS = frozenset(
    _csv(
        ".gitattributes,tach.toml,ty.tests.toml,.pre-commit-config.yaml,"
        "pnpm-lock.yaml,pnpm-workspace.yaml,package.json,Taskfile.yml,mise.toml,"
        ".node-version,.python-version,.task-version,uv.lock,pyproject.toml"
    )
)
_HR_PREFIXES = (
    *_csv("backtest,data,execution,features,portfolio,risk,strategy", "packages/", "/"),
    *_csv("builders,processes,queries", _D_APP, "/"),
    *_csv(
        "_strategy_v3_mappers,account_ledger,account_review,backtest,factor_lab,"
        "instrument_risk,markets_v2,paper,portfolio_,review_cockpit,risk_v2,"
        "screener_v2,signals_v2,strategy,today",
        f"{_D_API}api/routes/",
    ),
    *_csv(
        "account_ledger,account_review,backtest,factor_lab,markets_v2,paper,"
        "portfolio_,review_cockpit,signals_v2,strategy,today_v2",
        f"{_D_API}models/",
    ),
)
_HR_EXACT = frozenset(
    (
        *_csv(
            "account_ledger,backtest,data_product_operations,ingestion,"
            "manual_attachments,mutation_idempotency,paper_account,paper_session,"
            "quality_check,quality_reconciliation,signals_v2,strategy,universe",
            f"{_D_APP}commands/",
            ".py",
        ),
        *_csv(
            "flows/backtest,flows/backtest_attempt,paper_eod,scheduler,subprocess_executor",
            f"{_D_API}jobs/",
            ".py",
        ),
    )
)
CONTRACT_PROVIDER_PATHS = frozenset(
    (".redocly.yaml", *_csv("main,middleware,openapi_contract", _D_API, ".py"))
)
_CONTRACT_PREFIXES = _csv(
    "contracts/,tooling/contracts/,apps/backend/src/ditto_apps/api/,"
    "apps/backend/src/ditto_apps/models/,apps/web/src/api/,apps/web/scripts/gen-api"
)
_STATUS_S = "status --porcelain=v1 -z --untracked-files=all --no-renames --"
_STATUS_ARGS = _STATUS_S.split()
FORBIDDEN_PACKAGE_MANAGER_FILES = frozenset(
    _csv(
        ".npmrc,.pnp.cjs,.pnp.loader.mjs,.pnpmfile.cjs,.yarnrc,.yarnrc.yml,"
        "bun.lock,bun.lockb,bunfig.toml,npm-shrinkwrap.json,package-lock.json,"
        "pnpm-workspace.yml,yarn.lock"
    )
)
FORBIDDEN_PACKAGE_MANAGER_DIRECTORIES = frozenset({".pnpm-store", ".yarn"})
_WALK_EXCLUDED = frozenset(
    {".cache", ".git", ".pixi", ".venv", "artifacts", "node_modules"}
)


def _git(cwd: Path | None, *args: str, check: bool = False):
    t = GIT_TIMEOUT_SECONDS
    return subprocess.run(
        ["git", *args], cwd=cwd, timeout=t, capture_output=True, check=check
    )


def changed_paths(root: Path) -> list[str]:
    res = _git(root, *_STATUS_ARGS)
    if res.returncode != 0:
        raise RuntimeError(
            res.stderr.decode(errors="replace").strip() or "git status failed"
        )
    paths: list[str] = []
    for raw in res.stdout.split(b"\0"):
        if raw:
            if len(raw) < len(b"XY path") or raw[2:3] != b" ":
                raise RuntimeError("unsupported git status record")
            paths.append(os.fsdecode(raw[3:]))
    return sorted(paths)


def git_root(start: Path | None = None) -> Path:
    out = (
        _git(start, "rev-parse", "--show-toplevel", check=True).stdout.decode().strip()
    )
    return Path(out).resolve()


def current_branch(root: Path) -> str:
    return _git(root, "branch", "--show-current").stdout.decode().strip()


def command_from_payload(payload: dict[str, Any]) -> str:
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and isinstance(ti.get("command"), str):
        return ti["command"]
    return cmd if isinstance(cmd := payload.get("command"), str) else ""


def _split_raw_segments(command: str) -> list[str]:
    out, buf, q, i, n = [], [], "", 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and q != "'" and i + 1 < n:
            buf.extend((ch, command[i + 1]))
            i += 2
            continue
        if not q and (ch in {";", "\n", "|"} or command[i : i + 2] in {"&&", "||"}):
            out.append("".join(buf))
            buf.clear()
            i += 2 if command[i : i + 2] in {"&&", "||"} else 1
            continue
        if q == ch:
            q = ""
        elif not q and ch in {"'", '"'}:
            q = ch
        buf.append(ch)
        i += 1
    return [*out, "".join(buf)] if buf else out


def _split_segments(command: str) -> list[list[str]]:
    segs: list[list[str]] = []
    cleaned = _HEREDOC_RE.sub(r"\1", command)
    for raw in _split_raw_segments(cleaned):
        if not raw.strip():
            continue
        try:
            toks = shlex.split(raw, posix=True)
        except ValueError:
            toks = raw.split()
        if toks:
            segs.append(toks)
    return segs


def _unwrap(tokens: Sequence[str]) -> tuple[str, list[str], bool, str | None]:
    i, split_flag, chdir = 0, False, None
    while i < len(tokens):
        if _ENV_RE.fullmatch(tokens[i]):
            i += 1
            continue
        name = Path(tokens[i]).name
        if name not in {"env", "command", "exec", "time", "nohup"}:
            return name, list(tokens[i + 1 :]), split_flag, chdir
        i += 1
        while i < len(tokens) and (
            tokens[i].startswith("-") or _ENV_RE.fullmatch(tokens[i])
        ):
            a = tokens[i]
            if a == "--":
                i += 1
                break
            if (
                name == "command"
                and not a.startswith("--")
                and ({"v", "V"} & set(a[1:]))
            ):
                return "", [], split_flag, chdir
            if name == "env":
                split_flag |= a.startswith(("-S", "--split-string"))
                if a in {"-C", "--chdir"} and i + 1 < len(tokens):
                    chdir, i = tokens[i + 1], i + 2
                    continue
                if a.startswith("--chdir="):
                    chdir, i = a.split("=", 1)[1], i + 1
                    continue
            i += (
                2
                if (name == "env" and a in {"-u", "--unset"} and i + 1 < len(tokens))
                else 1
            )
    return "", [], split_flag, chdir


def git_command(
    tokens: Sequence[str], base: Path
) -> tuple[str, list[str], Path] | None:
    exe, args, _, chdir = _unwrap(tokens)
    if exe != "git":
        return None
    cur, i = (base / chdir).resolve() if chdir else base, 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            cur, i = (cur / args[i + 1]).resolve(), i + 2
        elif args[i].startswith("-C") and len(args[i]) > len("-C"):
            cur, i = (cur / args[i][2:]).resolve(), i + 1
        else:
            i += 2 if args[i] in {"-c", "--git-dir", "--work-tree"} else 1
    return (args[i], args[i + 1 :], cur) if i < len(args) else ("", [], cur)


def _first_pos(args: Sequence[str], val_opts: frozenset[str] = frozenset()) -> str:
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return args[i + 1] if i + 1 < len(args) else ""
        if not a.startswith("-"):
            return a
        i += 2 if a in val_opts else 1
    return ""


_GIT_VAL_OPTS = frozenset(
    _csv(
        "-m,--message,-F,--file,-C,--reuse-message,-c,--reedit-message,-t,--template,"
        "-o,--push-option,--author,--date,--cleanup,--fixup,--squash,--trailer,--repo"
    )
)


def _git_flags(args: Sequence[str]) -> tuple[list[str], str]:
    longs, shorts, i = [], [], 0
    while i < len(args) and (a := args[i]) != "--":
        if a in _GIT_VAL_OPTS:
            (longs if a.startswith("--") else shorts).append(
                a.lstrip("-") if not a.startswith("--") else a
            )
            i += 2
            continue
        if a.startswith("--"):
            longs.append(a)
        elif a.startswith("-") and len(a) > 1:
            for ch in a[1:]:
                shorts.append(ch)
                if ch in "mFCcto":
                    break
        i += 1
    return longs, "".join(shorts)


def _git_violation(tokens: Sequence[str], branch: str) -> str | None:
    if (inv := git_command(tokens, Path())) is None:
        return None
    sub, args, _ = inv
    longs, short = _git_flags(args)
    force = (
        any(a.startswith("--force") for a in longs)
        or "f" in short
        or "--mirror" in longs
    )
    if sub == "push" and (force or any(a.startswith("+") for a in args)):
        return "force push is blocked; publish a normal branch update"
    if sub == "reset" and "--hard" in longs:
        return "git reset --hard is blocked because it can discard work"
    if sub in {"commit", "push"} and (
        "--no-verify" in longs or (sub == "commit" and "n" in short)
    ):
        return "--no-verify is blocked; fix or report the failing gate"
    push_main = sub == "push" and any(
        a.split(":")[-1] in {"main", "refs/heads/main"} for a in args
    )
    if (branch == "main" and sub in {"commit", "push"}) or push_main:
        return "commit and push are blocked on main; create a feature branch"
    return None


def _is_rm_rf(args: Sequence[str]) -> bool:
    flags: set[str] = set()
    for a in args:
        if a == "--" or not a.startswith("-"):
            break
        flags.update(
            (a[2],)
            if a in {"--recursive", "--force"}
            else (() if a.startswith("--") else a[1:])
        )
    return {"r", "f"} <= flags


def segment_violation(tokens: Sequence[str], branch: str) -> str | None:
    exe, args, split_flag, _ = _unwrap(tokens)
    if split_flag:
        return "env -S/--split-string is blocked; run the command directly"
    if v := _git_violation(tokens, branch):
        return v
    if exe == "rm" and _is_rm_rf(args):
        return "recursive forced deletion is blocked; use an exact recoverable op"
    if exe == "corepack" and args:
        exe, args = Path(args[0]).name, args[1:]
    if exe in {"npx", "pnpx", "bunx"} or (
        exe in {"npm", "yarn", "bun"}
        and _first_pos(args, frozenset({"--prefix", "--cwd", "-C"})) in _JS_MUT
    ):
        return "non-pnpm JS package execution is blocked; use the root pnpm workspace"
    mi = args.index("-m") if "-m" in args else -1
    pip_ops = {"install", "uninstall"}
    pip_m = (
        bool(_PY_RE.fullmatch(exe))
        and 0 <= mi + 1 < len(args)
        and bool(_PIP_RE.fullmatch(args[mi + 1]))
        and _first_pos(args[mi + 2 :]) in pip_ops
    )
    pip_d = bool(_PIP_RE.fullmatch(exe)) and _first_pos(args) in pip_ops
    if pip_d or pip_m or (exe in _PY_MUT and _first_pos(args) in _PY_MUT[exe]):
        return "direct Python env mutation is blocked; use the repository uv workflow"
    return None


def policy_violation(command: str, branch: str) -> str | None:
    for seg in _split_segments(command):
        if v := segment_violation(seg, branch):
            return v
    return None


def effective_cwd(payload: dict[str, Any], fallback: Path) -> Path:
    session = payload.get("cwd", str(fallback))
    if not isinstance(session, str) or not session:
        raise ValueError("hook cwd must be a nonempty path")
    directory = (fallback / session).resolve()
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and (ov := ti.get("workdir", ti.get("cwd"))) is not None:
        if not isinstance(ov, str) or not ov:
            raise ValueError("tool cwd must be a nonempty path")
        directory = (directory / ov).resolve()
    return directory


def shell_commands(payload: dict[str, Any], root: Path) -> list[tuple[list[str], Path]]:
    cur, out = effective_cwd(payload, root), []
    for seg in _split_segments(command_from_payload(payload)):
        if seg[0] == "cd" and len(seg) > 1 and seg[1] != "-":
            cur = (cur / seg[1]).resolve()
            continue
        out.append((seg, cur))
    return out


def _bash_write_paths(payload: dict[str, Any], root: Path) -> list[str]:
    paths: list[str] = []
    for tokens, directory in shell_commands(payload, root):
        exe, args, _, chdir = _unwrap(tokens)
        base = (directory / chdir).resolve() if chdir else directory
        try:
            repo_root = git_root(base)
        except (OSError, subprocess.SubprocessError):
            repo_root = root.resolve()
        paths.extend(
            str(directory / tokens[i + 1])
            for i, tok in enumerate(tokens[:-1])
            if tok in {">", ">>"}
        )
        if exe == "uv":
            sub, flags = _first_pos(args, _UV_VAL_OPTS), set(args)
            uv_ro = {"--locked", "--frozen", "--check"}
            mut = (
                (sub in {"lock", "add", "remove"} and "--check" not in flags)
                or (sub == "sync" and not (uv_ro & flags))
                or (sub == "run" and not ((uv_ro | {"--no-sync", "--offline"}) & flags))
            )
            if mut:
                paths.append(str(repo_root / "uv.lock"))
        elif exe == "pnpm":
            sub = _first_pos(args, frozenset({"-C", "--dir", "--filter"}))
            if sub in {"add", "remove", "rm", "update", "up"} or (
                sub in {"install", "i"} and "--frozen-lockfile" not in args
            ):
                paths.append(str(repo_root / "pnpm-lock.yaml"))
        paths.extend(str(repo_root / t) for t in generator_write_targets(tokens))
    return paths


def extract_edited_paths(payload: dict[str, Any], root: Path) -> list[str]:
    raw: list[str] = []
    directory = effective_cwd(payload, root)
    tool, ti = payload.get("tool_name"), payload.get("tool_input")
    if isinstance(ti, dict):
        raw.extend(v for k in ("file_path", "path") if isinstance(v := ti.get(k), str))
        if isinstance(cmd := ti.get("command"), str):
            if tool == "apply_patch":
                raw.extend(m.group(1).strip() for m in _PATCH_RE.finditer(cmd))
            elif tool == "Bash":
                raw.extend(_bash_write_paths(payload, root))
    raw.extend(v for k in ("file_path", "path") if isinstance(v := payload.get(k), str))
    resolved_root, out = root.resolve(), set()
    for r in raw:
        cand = Path(r) if Path(r).is_absolute() else directory / r
        try:
            res = cand.resolve()
            out.add(res.relative_to(resolved_root).as_posix())
        except ValueError:
            out.add(cand.resolve().as_posix())
        except OSError:
            continue
    return sorted(out)


def extract_python_paths(payload: dict[str, Any], root: Path) -> list[Path]:
    return [
        root / p for p in extract_edited_paths(payload, root) if Path(p).suffix == ".py"
    ]


def is_web_format_target(p: str) -> bool:
    ok = p.startswith("apps/web/") and Path(p).suffix in _WEB_EXTS
    return ok and p not in _WEB_SKIP and not p.startswith(_WEB_SKIP_PREF)


def extract_web_format_paths(payload: dict[str, Any], root: Path) -> list[Path]:
    out: list[Path] = []
    for p in extract_edited_paths(payload, root):
        if is_web_format_target(p):
            out.append(root / p)
        elif (
            Path(p).is_absolute() and Path(p).suffix in _WEB_EXTS and "/apps/web/" in p
        ):
            out.append(Path(p))
    return out


def group_targets(paths: Sequence[str], root: Path) -> dict[Path, list[str]]:
    root, grouped = root.resolve(), {}
    for raw in paths:
        target, tr = (root / raw).resolve(), root
        if not target.is_relative_to(root):
            par = target.parent
            while not par.exists() and par != par.parent:
                par = par.parent
            try:
                tr = git_root(par)
            except (OSError, subprocess.SubprocessError):
                tails = (
                    Path(*target.parts[i:]).as_posix() for i in range(len(target.parts))
                )
                if any(protected_resources((t,)) for t in tails):
                    raise ValueError(
                        f"Cannot resolve protected worktree: {target}"
                    ) from None
                tr = par
        grouped.setdefault(tr, []).append(target.relative_to(tr).as_posix())
    return grouped


def is_test(path: str) -> bool:
    return "/tests/" in path or path.startswith("tests/")


def _special_cat(path: str) -> str | None:
    if path in _ROOT_GATE_PATHS or path.startswith(".github/"):
        return "root"
    skill_ext = (".md", ".rst", ".yaml", ".yml", ".toml", ".json", ".txt")
    if path.startswith(".agents/skills/") and path.endswith(skill_ext):
        return "skills"
    if path.startswith((".agents/", ".codex/", ".zcode/", "tooling/agent_harness/")):
        return "harness"
    if path.startswith("apps/web/design/specs/"):
        return "web"
    if path.startswith("apps/backend/tests/fixtures/contracts/"):
        return "backend-tests"
    is_doc = path != "apps/web/DESIGN.md" and (
        path.endswith((".md", ".rst"))
        or (path.startswith(("docs/", "deploy/")) and path.endswith(".txt"))
    )
    return "docs" if is_doc else None


def path_categories(path: str) -> set[str]:
    if hit := _special_cat(path):
        return {hit}
    cats: set[str] = set()
    if path in CONTRACT_PROVIDER_PATHS or path.startswith(_CONTRACT_PREFIXES):
        cats.add("contract")
    if path in _HR_EXACT or path.startswith(_HR_PREFIXES):
        cats.add("backend-tests" if is_test(path) else "high-risk")
    elif not cats and path.startswith(
        ("packages/", "apps/backend/", "config/", "scripts/")
    ):
        cats.add("backend-tests" if is_test(path) else "backend")
    elif not cats and path.startswith("apps/web/"):
        cats.add("web")
    return cats or {"unknown"}


def path_classes(paths: Sequence[str], *, root: Path | None = None) -> set[str]:
    classes = {c for p in paths for c in path_categories(p)}
    prose = [
        p
        for p in paths
        if p.endswith((".md", ".rst")) or path_categories(p) in ({"docs"}, {"skills"})
    ]
    if root is not None and prose:
        if any(
            (c := root / p).is_symlink() or (c.is_file() and c.stat().st_mode & 0o111)
            for p in prose
        ):
            classes.add("root")
        res = _git(root, "ls-files", "--stage", "-z", "--", *prose)
        if res.returncode:
            classes.add("unknown")
        elif any(r and not r.startswith(b"100644 ") for r in res.stdout.split(b"\0")):
            classes.add("root")
    return classes


def classify_diff(paths: Sequence[str], *, root: Path | None = None) -> str:
    if not paths:
        return "none"
    nd = path_classes(paths, root=root) - {"docs"}
    if not nd:
        res = "docs"
    elif nd in ({"harness"}, {"contract", "high-risk"}):
        res = "harness" if nd == {"harness"} else "contract-high-risk"
    elif "unknown" in nd:
        res = "unknown"
    elif "root" in nd or (bool(nd & {"harness", "skills"}) and len(nd) > 1):
        res = "root"
    elif "web" in nd and nd != {"web"}:
        res = "cross-stack"
    elif nd <= {"contract", "backend", "backend-tests"} and "contract" in nd:
        res = "contract"
    elif nd <= {"high-risk", "backend", "backend-tests"} and "high-risk" in nd:
        res = "high-risk"
    elif nd <= {"backend", "backend-tests"}:
        res = "backend" if "backend" in nd else "backend-tests"
    else:
        res = next(iter(nd)) if len(nd) == 1 else "cross-stack"
    return res


def test_owner(path: str) -> str | None:
    p = Path(path).parts
    if len(p) >= _MIN_PKG_TEST_PARTS and p[0] == "packages" and p[2] == "tests":
        return f"packages/{p[1]}/tests"
    if p[:3] == ("apps", "backend", "tests"):
        return "apps/backend/tests"
    return "tests" if p and p[0] == "tests" else None


def _nul_paths(root: Path, *args: str) -> set[str] | None:
    try:
        res = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    except OSError:
        return None
    return (
        {os.fsdecode(r) for r in res.stdout.split(b"\0") if r}
        if res.returncode == 0
        else None
    )


def repository_paths(root: Path) -> set[str]:
    idx = _nul_paths(root, "ls-files", "--cached", "-z", "--")
    un = _nul_paths(root, "ls-files", "--others", "--exclude-standard", "-z", "--")
    if idx is not None and un is not None:
        return idx | {p for p in un if (root / p).is_file() or (root / p).is_symlink()}
    out: set[str] = set()
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _WALK_EXCLUDED]
        base = Path(cur)
        out.update((base / f).relative_to(root).as_posix() for f in files)
    return out


def is_forbidden_package_manager_path(path: str) -> bool:
    parts = Path(path).parts
    if not parts:
        return False
    name = parts[-1]
    return (
        (name in {"pnpm-lock.yaml", "pnpm-workspace.yaml"} and len(parts) > 1)
        or name in FORBIDDEN_PACKAGE_MANAGER_FILES
        or bool(FORBIDDEN_PACKAGE_MANAGER_DIRECTORIES.intersection(parts))
    )


def policy_liveness_targets() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (exact_files, prefixes) referenced by high-risk/root/contract policy."""
    ex = tuple(sorted(_ROOT_GATE_PATHS | _HR_EXACT | CONTRACT_PROVIDER_PATHS))
    return ex, tuple(sorted((*_HR_PREFIXES, *_CONTRACT_PREFIXES)))


def forbidden_package_manager_paths(root: Path) -> tuple[str, ...]:
    ps = repository_paths(root)
    return tuple(sorted(p for p in ps if is_forbidden_package_manager_path(p)))


TELEMETRY_REL = ".cache/ditto-agent-harness/telemetry.jsonl"
_TEL_K = frozenset(
    _csv(
        "duration_ms,event,host,outcome,rule,"
        "selected_count,selection_ratio,source,total_tests"
    )
)


def _compact_lines(lines: list[str], max_lines: int, max_bytes: int) -> list[str]:
    limit = max(1, max_lines // 2) if max_lines > 0 else len(lines)
    kept, used = [], 0
    for raw in reversed(lines):
        size = len(raw.encode("utf-8")) + 1
        if kept and (len(kept) >= limit or used + size > max_bytes):
            break
        if size > max_bytes:
            continue
        kept.append(raw)
        used += size
    kept.reverse()
    return kept


def record_telemetry(
    root: Path, entry: dict[str, Any], *, max_lines: int = 400, max_bytes: int = 131_072
) -> None:
    """Append one sanitized local-only telemetry event with locked compaction."""
    if os.environ.get("DITTO_HARNESS_TELEMETRY") == "0":
        return
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    record.update({k: entry[k] for k in sorted(_TEL_K) if entry.get(k) is not None})
    path = root / TELEMETRY_REL
    try:
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a+", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            lines = path.read_text("utf-8", errors="ignore").splitlines()
            if path.stat().st_size > max_bytes or (0 < max_lines < len(lines)):
                kept = _compact_lines(lines, max_lines, max_bytes)
                tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
                tmp.write_text(("\n".join(kept) + "\n") if kept else "", "utf-8")
                tmp.replace(path)
    except (OSError, ValueError, TypeError):
        return
