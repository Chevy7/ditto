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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tooling.agent_harness.lease import generator_write_targets, protected_resources

GIT_TIMEOUT_SECONDS, _MIN_PKG_TEST_PARTS = 0.5, 3
_PIP_RE = re.compile(r"^pip(?:\d+(?:\.\d+)*)?$")
_PY_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=.*")
_ENV_VALUE_OPTIONS = frozenset({"-u", "--unset", "-C", "--chdir"})
_GIT_BLOCKED_ENV_VARS = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
    }
)
_GIT_GLOBAL_VALUE_OPTIONS = frozenset(
    {"-c", "--namespace", "--attr-source", "--config-env"}
)
_SUBSHELL_EXECUTABLES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_VALIDATED_DOC_PATHS = frozenset(
    {
        "CONTEXT.md",
        "docs/engineering/agent-harness.md",
        "docs/engineering/toolchain.md",
        "docs/engineering/testing.md",
    }
)
VALIDATED_DOC_PATHS = _VALIDATED_DOC_PATHS
_MAX_WRAPPER_DEPTH = 3
_COREPACK_RUNNERS = frozenset({"pnpm", "yarn", "npm", "npx", "pnpx", "bun", "bunx"})
_DIRECT_GEN_SCRIPTS = frozenset(
    {"gen-api.sh", "generate-route-tree.mjs", "export-tokens.ts"}
)
_REDIR_TOKEN_RE = re.compile(r"^(?:&>>|&>|[0-9]*(?:<<<|<<-?|>>|>\||<>|>&|<&|[<>]))$")
_WRITE_REDIR_RE = re.compile(r"^(?:&>>|&>|[0-9]*(?:>>|>\||<>|>))$")
_SHELL_WORDS = re.compile(
    r"""&&|\|\||&>>|&>|[0-9]+(?:<<<|<<-?|>>|>\||<>|>&|<&|[<>])"""
    r"""|<<<|<<-?|>>|>\||<>|>&|<&|[<>]|[;&|()\n]"""
    r"""|(?:[^\s;&|<>()"'\\]|\\.|"(?:[^"\\]|\\.)*"|'[^']*')+"""
)
_PIP_VALUE_OPTIONS = frozenset(
    {
        "--python",
        "--proxy",
        "--timeout",
        "--retries",
        "--cert",
        "--client-cert",
        "--cache-dir",
        "--log",
    }
)
_PYTHON_VALUE_OPTIONS = frozenset({"-W", "-X"})
_JS_VALUE_OPTIONS = frozenset({"-C", "--cwd", "--prefix", "--dir"})
_PNPM_VALUE_OPTIONS = frozenset(
    {
        "-C",
        "--dir",
        "--cwd",
        "--filter",
        "-F",
        "--config",
        "--store-dir",
        "--workspace-concurrency",
        "--reporter",
    }
)
_UV_VALUE_OPTIONS = frozenset(
    {
        "-C",
        "--config-setting",
        "--config-settings-package",
        "-P",
        "--upgrade-package",
        "--upgrade-group",
        "-f",
        "--find-links",
        "-i",
        "--index-url",
        "-p",
        "--python",
        "-w",
        "--with",
        "--allow-insecure-host",
        "--cache-dir",
        "--color",
        "--config-file",
        "--cwd",
        "--default-index",
        "--directory",
        "--env-file",
        "--exclude-newer",
        "--exclude-newer-package",
        "--extra",
        "--extra-index-url",
        "--fork-strategy",
        "--from",
        "--group",
        "--index",
        "--index-strategy",
        "--keyring-provider",
        "--link-mode",
        "--no-binary-package",
        "--no-build-isolation-package",
        "--no-build-package",
        "--no-editable-package",
        "--no-extra",
        "--no-group",
        "--no-sources-package",
        "--only-group",
        "--package",
        "--prerelease",
        "--prerelease-package",
        "--project",
        "--python-platform",
        "--refresh-package",
        "--reinstall-package",
        "--resolution",
        "--with-editable",
        "--with-requirements",
    }
)
_COPY_MOVE_VALUE_OPTIONS = {
    "cp": frozenset({"-S", "--suffix"}),
    "mv": frozenset({"-S", "--suffix"}),
    "install": frozenset(
        {"-g", "--group", "-m", "--mode", "-o", "--owner", "-S", "--suffix"}
    ),
}
_PATCH_RE = re.compile(
    r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to):\s*(.+)$", re.MULTILINE
)
_WEB_EXTS = frozenset({".ts", ".tsx", ".js", ".mjs", ".css", ".json"})
_WEB_SKIP = frozenset({"apps/web/src/routeTree.gen.ts"})
_WEB_SKIP_PREF = tuple(
    f"apps/web/{p}" for p in ("src/api/generated/", "dist/", "node_modules/")
)


class _ShellWord(str):
    """Retain whether a redirection token was shell syntax or quoted data."""

    redirect: bool = False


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
ROOT_GATE_PATHS = _ROOT_GATE_PATHS
_HR_PREFIXES = (
    *_csv("backtest,data,execution,features,portfolio,risk,strategy", "packages/", "/"),
    *_csv("builders,processes,queries", _D_APP, "/"),
    *_csv(
        "_strategy_mappers,account_ledger,account_review,backtest,factor_lab,"
        "instrument_risk,markets,paper,portfolio_,review_cockpit,risk,"
        "screener,signals,strategies,strategy,today",
        f"{_D_API}api/routes/",
    ),
    *_csv(
        "account_ledger,account_review,backtest,factor_lab,markets,paper,"
        "portfolio_,review_cockpit,signals,strategies,strategy,today",
        f"{_D_API}models/",
    ),
)
_HR_EXACT = frozenset(
    (
        *_csv(
            "account_ledger,backtest,ingestion,"
            "manual_attachments,paper_account,paper_session,"
            "quality_check,quality_reconciliation,signals,strategy,universe",
            f"{_D_APP}commands/",
            ".py",
        ),
        *_csv(
            "flows/backtest,flows/backtest_attempt,scheduler,subprocess_executor",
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
_WALK_EXCLUDED = frozenset({".cache", ".git", ".pixi", ".venv", "node_modules"})


def clean_git_env() -> dict[str, str]:
    """Return environment stripped of GIT_* overrides for isolated git subprocesses."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _clean_git_env() -> dict[str, str]:
    return clean_git_env()


def _git(cwd: Path | None, *args: str, check: bool = False):
    t = GIT_TIMEOUT_SECONDS
    env = _clean_git_env() if cwd is not None else None
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, timeout=t, capture_output=True, check=check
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


_HEREDOC_DELIM_STOP = frozenset(" \t\r\n;&|<>()")
_SAFE_HEREDOC_DELIM_RE = re.compile(r"""(?:'([^'\r\n]+)'|"([^"\\$`\r\n]+)")""")
_LINE_CONT = frozenset({"\\\n", "\\\r\n"})
_ANSI_C_ERROR = "ANSI-C $'...' quoting is not supported for reliable hook analysis"


def _parse_heredoc_delimiter(line: str, pos: int) -> tuple[str, int]:
    """Parse a literal quoted heredoc delimiter starting at ``pos`` on ``line``."""
    length = len(line)
    while pos < length and line[pos] in {" ", "\t"}:
        pos += 1
    match = _SAFE_HEREDOC_DELIM_RE.match(line, pos)
    if match is None:
        raise ValueError("Use a quoted heredoc delimiter for reliable hook analysis")
    end = match.end()
    if end < length and line[end] not in _HEREDOC_DELIM_STOP:
        raise ValueError("Use a quoted heredoc delimiter for reliable hook analysis")
    delim = match.group(1) or match.group(2)
    if not delim:
        raise ValueError("Use a quoted heredoc delimiter for reliable hook analysis")
    return delim, end


def _scan_unquoted_char(
    line: str,
    pos: int,
    pending: list[tuple[str, bool]],
) -> tuple[int, str | None, bool, bool]:
    """Step one unquoted char -> (next_pos, new_quote, stop_line, trailing_bs)."""
    ch = line[pos]
    if ch == "\\":
        at_eol = pos + 1 < len(line) and line[pos + 1] in {"\r", "\n"}
        return (
            (len(line), None, True, True) if at_eol else (pos + 2, None, False, False)
        )
    if line.startswith("$'", pos):
        raise ValueError(_ANSI_C_ERROR)
    if ch in {"'", '"'}:
        return pos + 1, ch, False, False
    if ch == "#" and (pos == 0 or line[pos - 1] in " \t;&|()<>"):
        return len(line), None, True, False
    if line.startswith("<<<", pos):
        return pos + 3, None, False, False
    if line.startswith("<<", pos):
        strip_tabs = line.startswith("<<-", pos)
        delim, end = _parse_heredoc_delimiter(line, pos + (3 if strip_tabs else 2))
        pending.append((delim, strip_tabs))
        return end, None, False, False
    return pos + 1, None, False, False


def _step_quoted_char(line: str, pos: int, quote: str) -> tuple[int, str | None]:
    if quote == '"' and line[pos] == "\\":
        return pos + 2, '"'
    return pos + 1, (None if line[pos] == quote else quote)


def _scan_heredoc_line(
    line: str,
    quote: str | None,
    pending: list[tuple[str, bool]],
    *,
    pending_dollar: bool = False,
) -> tuple[str | None, bool, bool]:
    """Scan one command line tracking quotes/escapes -> (quote, trailing_bs, dollar)."""
    if quote is None and pending_dollar:
        if line in _LINE_CONT:
            return None, True, True
        if line.startswith("'"):
            raise ValueError(_ANSI_C_ERROR)
    pos, length = 0, len(line)
    trailing_bs = False
    while pos < length:
        if quote is not None:
            pos, quote = _step_quoted_char(line, pos, quote)
            continue
        if line[pos] == "$" and line[pos + 1 :] in _LINE_CONT:
            return None, True, True
        pos, quote, stop, trailing_bs = _scan_unquoted_char(line, pos, pending)
        if stop:
            break
    return quote, trailing_bs, False


def _shell_source(command: str) -> str:
    """Quoted heredoc bodies are inert data; reject unquoted heredocs fail-closed."""
    source: list[str] = []
    quote: str | None = None
    pending_dollar = False
    active: tuple[str, bool] | None = None
    pending: list[tuple[str, bool]] = []
    for line in command.splitlines(keepends=True):
        if active is not None:
            delimiter, strip_tabs = active
            ending = line.rstrip("\r\n")
            if (ending.lstrip("\t") if strip_tabs else ending) == delimiter:
                active = pending.pop(0) if pending else None
            continue
        source.append(line)
        quote, trailing_bs, pending_dollar = _scan_heredoc_line(
            line, quote, pending, pending_dollar=pending_dollar
        )
        if quote is None and pending:
            if trailing_bs:
                raise ValueError(
                    "Use a quoted heredoc delimiter for reliable hook analysis"
                )
            active = pending.pop(0)
    if active is not None or pending:
        raise ValueError("Unterminated heredoc")
    return "".join(source)


def _is_redirect_token(token: str) -> bool:
    return isinstance(token, _ShellWord) and token.redirect


def _strip_redirections_with_indices(
    tokens: Sequence[str],
) -> tuple[list[str], list[int]]:
    """Remove shell redirection operators and targets while preserving indices."""
    cleaned: list[str] = []
    indices: list[int] = []
    index = 0
    while index < len(tokens):
        if _is_redirect_token(tokens[index]):
            index += 2
            continue
        cleaned.append(tokens[index])
        indices.append(index)
        index += 1
    return cleaned, indices


def _strip_redirections(tokens: Sequence[str]) -> list[str]:
    """Remove shell redirection operators and their immediate targets."""
    return _strip_redirections_with_indices(tokens)[0]


def _tokenized_segments(command: str) -> list[list[str]]:
    """Split shell command into segments while preserving redirect syntax tokens."""
    source = _shell_source(command)
    shlex.split(source)  # Fail closed on malformed quoting.
    words = _SHELL_WORDS.findall(source)
    segments: list[list[str]] = []
    tokens: list[str] = []
    for word in words:
        if word in {"&&", "||", ";", "&", "|", "(", ")", "\n"}:
            if tokens:
                segments.append(tokens)
                tokens = []
        elif _REDIR_TOKEN_RE.fullmatch(word):
            token = _ShellWord(word)
            token.redirect = True
            tokens.append(token)
        else:
            for value in shlex.split(word):
                token = _ShellWord(value)
                token.redirect = False
                tokens.append(token)
    if tokens:
        segments.append(tokens)
    syntax = words[:-1] if words and words[-1] == "\n" else words
    if any(
        (clean := _strip_redirections(segment)) and clean[0] == "cd"
        for segment in segments
    ) and any(word in {"|", "&", "||", ";", "\n", "(", ")"} for word in syntax):
        raise ValueError("Use cd only in an && chain, or set tool workdir explicitly")
    return segments


def _parse_env_short_cluster(
    option: str, tokens: Sequence[str], index: int
) -> tuple[int, str | None, bool]:
    """Parse one short ``env`` option cluster -> (next_index, chdir, uses_split)."""
    chars = option[1:]
    for pos, char in enumerate(chars):
        remainder = chars[pos + 1 :]
        if char == "S":
            return index + 1, None, True
        if char == "C":
            if remainder:
                return index + 1, remainder, False
            if index + 1 >= len(tokens):
                raise ValueError("env -C needs an explicit directory")
            return index + 2, tokens[index + 1], False
        if char == "u":
            return (index + 1 if remainder else index + 2), None, False
    return index + 1, None, False


def _consume_env_option(
    tokens: Sequence[str], index: int
) -> tuple[int, str | None, bool, str | None] | None:
    """Consume one ``env`` option/assignment, or None when the command starts."""
    option = tokens[index]
    if option in {"-S", "--split-string"} or option.startswith("--split-string="):
        step = 2 if option in {"-S", "--split-string"} else 1
        return index + step, None, True, None
    if option in {"-C", "--chdir"} or option.startswith("--chdir="):
        if option.startswith("--chdir="):
            next_index, chdir_target = index + 1, option.split("=", 1)[1]
        elif index + 1 < len(tokens):
            next_index, chdir_target = index + 2, tokens[index + 1]
        else:
            raise ValueError(f"env {option} needs an explicit directory")
        return next_index, chdir_target, False, None
    if option in _ENV_VALUE_OPTIONS:
        return index + 2, None, False, None
    if _ENV_RE.fullmatch(option) or option.startswith("--"):
        assigned = option.split("=", 1)[0] if _ENV_RE.fullmatch(option) else None
        return index + 1, None, False, assigned
    if option.startswith("-") and len(option) > 1:
        next_idx, chdir, uses_split = _parse_env_short_cluster(option, tokens, index)
        return next_idx, chdir, uses_split, None
    return None


def _scan_env_options(
    tokens: Sequence[str], index: int
) -> tuple[int, list[str], bool, set[str]]:
    """Scan ``env`` flags/assignments -> (next_index, chdirs, uses_split, env_vars)."""
    length = len(tokens)
    chdirs: list[str] = []
    env_vars: set[str] = set()
    uses_split = False
    while index < length:
        if tokens[index] == "--":
            return index + 1, chdirs, uses_split, env_vars
        consumed = _consume_env_option(tokens, index)
        if consumed is None:
            break
        index, chdir, flag_split, assigned = consumed
        if chdir is not None:
            chdirs.append(chdir)
        if assigned is not None:
            env_vars.add(assigned)
        uses_split = uses_split or flag_split
    return index, chdirs, uses_split, env_vars


def _skip_command_options(tokens: Sequence[str], index: int) -> int | None:
    """Return index after ``command`` options, or None for ``-v/-V`` lookup."""
    length = len(tokens)
    while index < length:
        option = tokens[index]
        if option == "--":
            return index + 1
        if option.startswith("-") and not option.startswith("--") and len(option) > 1:
            if any(flag in {"v", "V"} for flag in option[1:]):
                return None
            index += 1
            continue
        if option.startswith("-"):
            index += 1
            continue
        break
    return index


def _skip_wrapper_flags(tokens: Sequence[str], index: int, *, wrapper: str = "") -> int:
    while index < len(tokens) and tokens[index].startswith("-"):
        option = tokens[index]
        index += 1
        if option == "--":
            break
        if (
            wrapper == "exec"
            and not option.startswith("--")
            and option.find("a", 1) == len(option) - 1
        ):
            index += 1
    return index


def _skip_nice_options(tokens: Sequence[str], index: int) -> int:
    while index < len(tokens) and tokens[index].startswith("-"):
        option = tokens[index]
        index += 1
        if option == "--":
            break
        if option in {"-n", "--adjustment"} and index < len(tokens):
            index += 1
    return index


def _skip_timeout_options(tokens: Sequence[str], index: int) -> int:
    while index < len(tokens) and tokens[index].startswith("-"):
        option = tokens[index]
        index += 1
        if option == "--":
            break
        if option in {"-k", "--kill-after", "-s", "--signal"} and index < len(tokens):
            index += 1
    return index + 1 if index < len(tokens) else index


def _is_corepack_runner(tokens: Sequence[str], index: int) -> bool:
    return index + 1 < len(tokens) and Path(tokens[index + 1]).name in _COREPACK_RUNNERS


def _unwrap_index(
    tokens: Sequence[str],
) -> tuple[int | None, str, list[str], bool, list[str], set[str]]:
    """Unwrap redirects, env/command/exec/time/nohup, and corepack prefixes."""
    clean, orig_indices = _strip_redirections_with_indices(tokens)
    i, length = 0, len(clean)
    split_flag = False
    chdirs: list[str] = []
    env_vars: set[str] = set()
    while i < length:
        if _ENV_RE.fullmatch(clean[i]):
            env_vars.add(clean[i].split("=", 1)[0])
            i += 1
            continue
        name = Path(clean[i]).name
        if name == "env":
            i, env_dirs, env_split, added_vars = _scan_env_options(clean, i + 1)
            chdirs.extend(env_dirs)
            env_vars.update(added_vars)
            split_flag = split_flag or env_split
            continue
        if name == "command":
            next_i = _skip_command_options(clean, i + 1)
            if next_i is None:
                return None, "", [], split_flag, chdirs, env_vars
            i = next_i
            continue
        if name in {"exec", "time", "nohup", "builtin"}:
            i = _skip_wrapper_flags(clean, i + 1, wrapper=name)
            continue
        if name == "nice":
            i = _skip_nice_options(clean, i + 1)
            continue
        if name == "timeout":
            i = _skip_timeout_options(clean, i + 1)
            continue
        if name == "corepack" and _is_corepack_runner(clean, i):
            i += 1
            continue
        return (
            orig_indices[i],
            name,
            clean[i + 1 :],
            split_flag,
            chdirs,
            env_vars,
        )
    return None, "", [], split_flag, chdirs, env_vars


def _unwrap(
    tokens: Sequence[str],
) -> tuple[str, list[str], bool, list[str], set[str]]:
    _, exe, args, split_flag, chdirs, env_vars = _unwrap_index(tokens)
    return exe, args, split_flag, chdirs, env_vars


def _executable_index(tokens: Sequence[str], expected: str) -> int | None:
    idx, exe, _, _, _, _ = _unwrap_index(tokens)
    return idx if idx is not None and exe == expected else None


def _apply_chdirs(directory: Path, chdirs: Sequence[str]) -> Path:
    cur = directory
    for chdir in chdirs:
        cur = (cur / chdir).resolve()
    return cur


def env_directory(tokens: Sequence[str], directory: Path) -> Path:
    """Resolve chained ``env -C`` / ``--chdir`` overrides from ``directory``."""
    _, _, _, chdirs, _ = _unwrap(tokens)
    return _apply_chdirs(directory, chdirs)


def _consume_git_global_option(
    args: Sequence[str], index: int, cur: Path
) -> tuple[int, Path]:
    option = args[index]
    if option == "-C":
        if index + 1 >= len(args):
            raise ValueError("git -C needs a directory")
        return index + 2, (cur / args[index + 1]).resolve()
    if option.startswith("-C") and len(option) > len("-C"):
        return index + 1, (cur / option[2:]).resolve()
    if option.startswith(("--git-dir", "--work-tree")):
        raise ValueError("Use git -C with an explicit worktree")
    if option in {"-c", "--config-env"}:
        if index + 1 < len(args) and _is_blocked_git_config(args[index + 1]):
            raise ValueError("git -c core.hooksPath/alias override is blocked")
        return index + 2, cur
    if option.startswith(("-c", "--config-env=")):
        cfg_val = (
            option.split("=", 1)[1]
            if option.startswith("--config-env=")
            else option[2:]
        )
        if _is_blocked_git_config(cfg_val):
            raise ValueError("git -c core.hooksPath/alias override is blocked")
        return index + 1, cur
    return index + (2 if option in _GIT_GLOBAL_VALUE_OPTIONS else 1), cur


def git_command(
    tokens: Sequence[str], base: Path
) -> tuple[str, list[str], Path] | None:
    exe, args, _, chdirs, env_vars = _unwrap(tokens)
    if exe != "git":
        return None
    if _GIT_BLOCKED_ENV_VARS & env_vars:
        raise ValueError("Use git -C with an explicit worktree")
    cur = _apply_chdirs(base, chdirs)
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "--":
            i += 1
            break
        i, cur = _consume_git_global_option(args, i, cur)
    return (args[i], args[i + 1 :], cur) if i < len(args) else ("", [], cur)


def _is_blocked_git_config(spec: str) -> bool:
    key = spec.split("=", 1)[0].strip().lower()
    return key == "core.hookspath" or key.startswith("alias.")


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


_GIT_COMMIT_VALUE_OPTIONS = frozenset(
    _csv(
        "-m,--message,-F,--file,-C,--reuse-message,-c,--reedit-message,-t,--template,"
        "--author,--date,--cleanup,--fixup,--squash,--trailer"
    )
)
_GIT_COMMIT_SHORT_VALUE_CHARS = frozenset({"m", "F", "C", "c", "t"})


def _commit_has_no_verify(arguments: Sequence[str]) -> bool:
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--":
            break
        if arg == "--no-verify":
            return True
        if arg in _GIT_COMMIT_VALUE_OPTIONS:
            index += 2
            continue
        if arg.startswith("-") and not arg.startswith("--"):
            for pos, char in enumerate(arg[1:]):
                if char == "n":
                    return True
                if char in _GIT_COMMIT_SHORT_VALUE_CHARS:
                    if pos == len(arg) - 2:
                        index += 1
                    break
        index += 1
    return False


def _options_before_double_dash(arguments: Sequence[str]) -> list[str]:
    result: list[str] = []
    for arg in arguments:
        if arg == "--":
            break
        result.append(arg)
    return result


def _git_violation(tokens: Sequence[str], branch: str) -> str | None:
    if (inv := git_command(tokens, Path())) is None:
        return None
    sub, args, _ = inv
    flag_args = _options_before_double_dash(args)
    force = any(
        a.startswith("--force")
        or (a.startswith("-") and not a.startswith("--") and "f" in a[1:])
        for a in flag_args
    )
    reason: str | None = None
    if sub == "push" and (
        force or "--mirror" in flag_args or any(a.startswith("+") for a in args)
    ):
        reason = "force push is blocked; publish a normal branch update"
    elif sub == "reset" and "--hard" in flag_args:
        reason = "git reset --hard is blocked because it can discard work"
    elif (sub == "commit" and _commit_has_no_verify(args)) or (
        sub == "push" and "--no-verify" in flag_args
    ):
        reason = "--no-verify is blocked; fix or report the failing gate"
    elif sub == "push" and "--all" in flag_args:
        reason = "git push --all is blocked; push your feature branch explicitly"
    elif (branch == "main" and sub in {"commit", "push"}) or (
        sub == "push"
        and any(a.split(":")[-1] in {"main", "refs/heads/main"} for a in args)
    ):
        reason = "commit and push are blocked on main; create a feature branch"
    return reason


def _is_rm_rf(args: Sequence[str]) -> bool:
    flags: set[str] = set()
    for a in args:
        if a == "--":
            break
        if not a.startswith("-") or a == "-":
            continue
        flags.update(
            (a[2],)
            if a in {"--recursive", "--force"}
            else (() if a.startswith("--") else a[1:])
        )
    return bool({"r", "R"} & flags) and "f" in flags


def _python_m_pip_arguments(arguments: Sequence[str]) -> list[str] | None:
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--" or arg.startswith("-c"):
            return None
        if arg == "-m":
            if index + 1 < len(arguments) and _PIP_RE.fullmatch(arguments[index + 1]):
                return list(arguments[index + 2 :])
            return None
        if arg.startswith("-m"):
            module = arg[len("-m") :]
            return list(arguments[index + 1 :]) if _PIP_RE.fullmatch(module) else None
        if arg in _PYTHON_VALUE_OPTIONS:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        return None
    return None


def _uv_invocation(
    tokens: Sequence[str],
) -> tuple[str, list[str], list[str]] | None:
    exe, rest, _, _, _ = _unwrap(tokens)
    if exe != "uv":
        return None
    global_options: list[str] = []
    cursor = 0
    while cursor < len(rest) and rest[cursor].startswith("-"):
        option = rest[cursor]
        if option == "--":
            cursor += 1
            break
        global_options.append(option)
        cursor += 2 if option in _UV_VALUE_OPTIONS else 1
    subcommand = rest[cursor] if cursor < len(rest) else ""
    sub_args = list(rest[cursor + 1 :]) if cursor < len(rest) else []
    return subcommand, global_options, sub_args


def _uv_run_split(
    arguments: Sequence[str],
) -> tuple[list[str], list[str], bool]:
    """Split ``uv run`` options from the target command and report ``-m`` usage."""
    options: list[str] = []
    cursor = 0
    while cursor < len(arguments) and arguments[cursor].startswith("-"):
        option = arguments[cursor]
        if option == "--":
            cursor += 1
            break
        if option.startswith("--script="):
            return options, [option.split("=", 1)[1], *arguments[cursor + 1 :]], True
        if option.startswith("--module="):
            return options, [option.split("=", 1)[1], *arguments[cursor + 1 :]], True
        if option in {"-m", "--module", "--script"}:
            return options, list(arguments[cursor + 1 :]), True
        options.append(option)
        cursor += 2 if option in _UV_VALUE_OPTIONS else 1
    return options, list(arguments[cursor:]), False


def _js_env_violation(exe: str, args: Sequence[str]) -> str | None:
    if exe in {"npx", "pnpx", "bunx"} or (
        exe in {"npm", "yarn", "bun"} and _first_pos(args, _JS_VALUE_OPTIONS) in _JS_MUT
    ):
        return "non-pnpm JS package execution is blocked; use the root pnpm workspace"
    if exe == "pnpm" and _first_pos(args, _PNPM_VALUE_OPTIONS) == "dlx":
        return "pnpm dlx is blocked; use locked workspace binaries via pnpm exec"
    return None


def _python_env_violation(
    tokens: Sequence[str], exe: str, args: Sequence[str]
) -> str | None:
    pip_ops = {"install", "uninstall"}
    pip_m_args = _python_m_pip_arguments(args) if _PY_RE.fullmatch(exe) else None
    pip_m = (
        pip_m_args is not None and _first_pos(pip_m_args, _PIP_VALUE_OPTIONS) in pip_ops
    )
    pip_d = (
        bool(_PIP_RE.fullmatch(exe)) and _first_pos(args, _PIP_VALUE_OPTIONS) in pip_ops
    )
    uv_inv = _uv_invocation(tokens) if exe == "uv" else None
    uv_pip = (
        uv_inv is not None
        and uv_inv[0] == "pip"
        and _first_pos(uv_inv[2], _UV_VALUE_OPTIONS | _PIP_VALUE_OPTIONS)
        in {"install", "uninstall", "sync"}
    )
    if (
        pip_d
        or pip_m
        or uv_pip
        or (exe in _PY_MUT and _first_pos(args) in _PY_MUT[exe])
    ):
        return "direct Python env mutation is blocked; use the repository uv workflow"
    return None


def _subshell_command_string(exe: str, args: Sequence[str]) -> str | None:
    if exe == "eval":
        body = list(args[1:]) if args and args[0] == "--" else list(args)
        return " ".join(body).strip() or None
    if exe not in _SUBSHELL_EXECUTABLES:
        return None
    has_c, index = False, 0
    while index < len(args) and args[index].startswith(("-", "+")):
        arg = args[index]
        if arg == "--":
            index += 1
            break
        if arg == "-c" or (
            arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]
        ):
            has_c = True
            index += 1
            continue
        index += 2 if arg in {"-o", "+o", "--rcfile", "--init-file"} else 1
    return args[index] if has_c and index < len(args) else None


def _uv_run_inner_tokens(tokens: Sequence[str]) -> list[str] | None:
    inv = _uv_invocation(tokens)
    if inv is None or inv[0] != "run":
        return None
    _, target_cmd, is_mod_or_script = _uv_run_split(inv[2])
    if not target_cmd:
        return None
    if is_mod_or_script:
        for opt in inv[2]:
            if opt in {"-m", "--module"} or opt.startswith("--module="):
                return ["python", "-m", *target_cmd]
            if opt == "--" or not opt.startswith("-"):
                break
        return None
    return target_cmd


def _pnpm_exec_inner_tokens(args: Sequence[str]) -> list[str] | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        opt = args[index]
        if opt == "--":
            index += 1
            break
        index += 2 if opt in _PNPM_VALUE_OPTIONS else 1
    if index >= len(args) or args[index] != "exec":
        return None
    rest = list(args[index + 1 :])
    if rest and rest[0] == "--":
        rest = rest[1:]
    return rest or None


def _runner_inner_tokens(
    tokens: Sequence[str], exe: str, args: Sequence[str]
) -> list[str] | None:
    if exe == "uv":
        return _uv_run_inner_tokens(tokens)
    if exe == "pnpm":
        return _pnpm_exec_inner_tokens(args)
    return None


def _extract_attached_branch(
    arg: str, short_flags: frozenset[str], long_prefixes: tuple[str, ...]
) -> str | None:
    for prefix in long_prefixes:
        if arg.startswith(prefix) and len(arg) > len(prefix):
            return arg[len(prefix) :]
    if (
        arg.startswith("-")
        and not arg.startswith("--")
        and len(arg) > _CD_TOKEN_COUNT
        and arg[1] in short_flags
    ):
        return arg[2:]
    return None


def _normalize_branch_target(target: str) -> str:
    return "main" if target in {"main", "refs/heads/main"} else target


def _git_switch_target(sub: str, args: Sequence[str]) -> str | None:
    create_opts = (
        frozenset({"-c", "-C", "--create", "--force-create", "--orphan"})
        if sub == "switch"
        else frozenset({"-b", "-B", "--orphan"})
    )
    short_flags = frozenset({"c", "C"}) if sub == "switch" else frozenset({"b", "B"})
    long_prefixes = (
        ("--create=", "--force-create=", "--orphan=")
        if sub == "switch"
        else ("--orphan=",)
    )
    skip_val_opts = frozenset({"--conflict", "-U", "--unified"})
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            return None
        if arg in create_opts:
            return args[index + 1] if index + 1 < len(args) else None
        if attached := _extract_attached_branch(arg, short_flags, long_prefixes):
            return attached
        if arg in skip_val_opts:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        return arg
    return None


def branch_after_git_segment(tokens: Sequence[str], current_branch: str) -> str:
    try:
        inv = git_command(tokens, Path())
    except ValueError:
        return current_branch
    if inv is None or inv[0] not in {"switch", "checkout"}:
        return current_branch
    target = _git_switch_target(inv[0], inv[1])
    return _normalize_branch_target(target) if target else current_branch


def _nested_segment_violation(
    tokens: Sequence[str],
    exe: str,
    args: Sequence[str],
    branch: str,
    *,
    _depth: int,
) -> str | None:
    if _depth >= _MAX_WRAPPER_DEPTH:
        return None
    inner_cmd = _subshell_command_string(exe, args)
    if inner_cmd and (
        v := _policy_violation_impl(inner_cmd, branch, _depth=_depth + 1)
    ):
        return v
    inner_tokens = _runner_inner_tokens(tokens, exe, args)
    return (
        segment_violation(inner_tokens, branch, _depth=_depth + 1)
        if inner_tokens
        else None
    )


def segment_violation(
    tokens: Sequence[str], branch: str, *, _depth: int = 0
) -> str | None:
    exe, args, split_flag, _, _ = _unwrap(tokens)
    if split_flag:
        return "env -S/--split-string is blocked; run the command directly"
    if v := _git_violation(tokens, branch):
        return v
    if exe == "rm" and _is_rm_rf(args):
        return "recursive forced deletion is blocked; use an exact recoverable op"
    return (
        _js_env_violation(exe, args)
        or _python_env_violation(tokens, exe, args)
        or _nested_segment_violation(tokens, exe, args, branch, _depth=_depth)
    )


def _policy_violation_impl(command: str, branch: str, *, _depth: int = 0) -> str | None:
    if not " ".join(command.split()):
        return None
    try:
        segments = _tokenized_segments(command)
    except ValueError as err:
        return str(err)
    effective_branch = branch
    for seg in segments:
        try:
            if v := segment_violation(seg, effective_branch, _depth=_depth):
                return v
        except ValueError as err:
            return str(err)
        effective_branch = branch_after_git_segment(seg, effective_branch)
    return None


def policy_violation(command: str, branch: str) -> str | None:
    return _policy_violation_impl(command, branch, _depth=0)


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


_CD_TOKEN_COUNT = 2


def shell_commands(payload: dict[str, Any], root: Path) -> list[tuple[list[str], Path]]:
    cur, out = effective_cwd(payload, root), []
    for seg in _tokenized_segments(command_from_payload(payload)):
        clean = _strip_redirections(seg)
        if clean and clean[0] == "cd":
            if len(clean) != _CD_TOKEN_COUNT or clean[1] == "-":
                raise ValueError("Use cd with one explicit directory")
            if _redirection_targets(seg):
                redir_only = [
                    tok
                    for idx, tok in enumerate(seg)
                    if _is_redirect_token(tok)
                    or (idx > 0 and _is_redirect_token(seg[idx - 1]))
                ]
                out.append((redir_only, cur))
            cur = (cur / clean[1]).resolve()
            continue
        out.append((seg, cur))
    return out


def _redirection_targets(tokens: Sequence[str]) -> tuple[str, ...]:
    targets: list[str] = []
    for index, word in enumerate(tokens):
        if isinstance(word, _ShellWord) and not word.redirect:
            continue
        if index + 1 >= len(tokens):
            continue
        nxt = tokens[index + 1]
        is_write = bool(_WRITE_REDIR_RE.fullmatch(word)) or (
            word == ">&" and nxt != "-" and not nxt.isdigit()
        )
        if is_write:
            targets.append(nxt)
    return tuple(targets)


def _consume_copy_move_short_cluster(
    arguments: Sequence[str],
    index: int,
    value_options: frozenset[str],
    target_dirs: list[str],
) -> int:
    chars = arguments[index][1:]
    for pos, char in enumerate(chars):
        remainder = chars[pos + 1 :]
        if char == "t":
            if remainder:
                target_dirs.append(remainder)
                return index + 1
            if index + 1 < len(arguments):
                target_dirs.append(arguments[index + 1])
                return index + 2
            return index + 1
        if f"-{char}" in value_options:
            return index + 1 if remainder else index + 2
    return index + 1


def _consume_copy_move_option(
    arguments: Sequence[str],
    index: int,
    value_options: frozenset[str],
    target_dirs: list[str],
) -> int:
    arg = arguments[index]
    if arg in {"-t", "--target-directory"}:
        if index + 1 < len(arguments):
            target_dirs.append(arguments[index + 1])
        return index + 2
    if arg.startswith("--target-directory="):
        target_dirs.append(arg.split("=", 1)[1])
        return index + 1
    if arg.startswith("--"):
        return index + 2 if arg in value_options else index + 1
    if arg.startswith("-") and len(arg) > 1:
        return _consume_copy_move_short_cluster(
            arguments, index, value_options, target_dirs
        )
    return index + 1


def _copy_move_targets(
    executable: str, arguments: Sequence[str], directory: Path
) -> list[str]:
    value_options = _COPY_MOVE_VALUE_OPTIONS[executable]
    target_dirs: list[str] = []
    operands: list[str] = []
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--":
            operands.extend(arguments[index + 1 :])
            break
        if arg.startswith("-"):
            index = _consume_copy_move_option(
                arguments, index, value_options, target_dirs
            )
            continue
        operands.append(arg)
        index += 1
    if target_dirs:
        moved = [
            item
            for target_dir in target_dirs
            for item in (
                target_dir,
                *(str(Path(target_dir) / Path(src).name) for src in operands),
            )
        ]
        if executable == "mv":
            moved.extend(operands)
        return moved
    if not operands:
        return []
    destination = operands[-1]
    results = [destination]
    dest_path = (
        Path(destination)
        if Path(destination).is_absolute()
        else directory / destination
    )
    if len(operands) > 1 and (
        destination.endswith("/") or destination in {".", ".."} or dest_path.is_dir()
    ):
        results.extend(str(Path(destination) / Path(src).name) for src in operands[:-1])
    if executable == "mv" and len(operands) > 1:
        results.extend(operands[:-1])
    return results


def _sed_is_in_place(arguments: Sequence[str]) -> bool:
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--":
            break
        if arg == "--in-place" or arg.startswith("--in-place="):
            return True
        if arg in {"-e", "-f", "--expression", "--file"}:
            index += 2
            continue
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
            for pos, char in enumerate(arg[1:]):
                if char in {"i", "I"}:
                    return True
                if char in {"e", "f"}:
                    if pos == len(arg) - 2:
                        index += 1
                    break
        index += 1
    return False


def _positional_targets(
    arguments: Sequence[str], *, value_options: frozenset[str] = frozenset()
) -> list[str]:
    targets: list[str] = []
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--":
            targets.extend(arguments[index + 1 :])
            break
        if arg.startswith("-") and arg != "-":
            index += 2 if arg in value_options else 1
            continue
        targets.append(arg)
        index += 1
    return targets


def _git_write_targets(tokens: Sequence[str], directory: Path) -> list[str]:
    try:
        inv = git_command(tokens, directory)
    except ValueError:
        return []
    if inv is None:
        return []
    sub, args, cur = inv
    paths: list[str] = []
    if sub == "restore":
        paths = _positional_targets(
            args, value_options=frozenset({"-s", "--source", "--conflict"})
        )
    elif sub == "checkout" and "--" in args:
        paths = list(args[args.index("--") + 1 :])
    return [str(Path(p) if Path(p).is_absolute() else cur / p) for p in paths]


def _command_direct_candidates(
    exe: str, args: Sequence[str], directory: Path
) -> list[str]:
    if exe in {"cp", "install", "mv", "ln"}:
        copy_key = "cp" if exe == "ln" else exe
        return _copy_move_targets(copy_key, args, directory)
    if exe in {"tee", "rm", "unlink"}:
        return _positional_targets(args)
    if exe == "truncate":
        return _positional_targets(
            args, value_options=frozenset({"-s", "--size", "-r", "--reference"})
        )
    if exe == "dd":
        return [
            arg.split("=", 1)[1]
            for arg in args
            if arg.startswith("of=") and len(arg) > len("of=")
        ]
    if exe == "sed" and _sed_is_in_place(args):
        return list(args)
    return []


def _nested_write_targets(
    tokens: Sequence[str],
    exe: str,
    args: Sequence[str],
    directory: Path,
    *,
    _depth: int,
) -> list[str]:
    if _depth >= _MAX_WRAPPER_DEPTH:
        return []
    out: list[str] = []
    if inner_cmd := _subshell_command_string(exe, args):
        try:
            inner_dir = directory
            for inner_seg in _tokenized_segments(inner_cmd):
                clean_seg = _strip_redirections(inner_seg)
                if (
                    clean_seg
                    and clean_seg[0] == "cd"
                    and len(clean_seg) == _CD_TOKEN_COUNT
                ):
                    inner_dir = (inner_dir / clean_seg[1]).resolve()
                    continue
                for redir in _redirection_targets(inner_seg):
                    rp = Path(redir)
                    out.append(str(rp if rp.is_absolute() else inner_dir / rp))
                out.extend(
                    _direct_write_targets(inner_seg, inner_dir, _depth=_depth + 1)
                )
        except ValueError:
            pass
    if inner_tokens := _runner_inner_tokens(tokens, exe, args):
        out.extend(_direct_write_targets(inner_tokens, directory, _depth=_depth + 1))
    return out


def _direct_write_targets(
    tokens: Sequence[str], directory: Path, *, _depth: int = 0
) -> list[str]:
    exe, args, _, _, _ = _unwrap(tokens)
    candidates = _command_direct_candidates(exe, args, directory)
    out = [str(Path(c) if Path(c).is_absolute() else directory / c) for c in candidates]
    if exe == "git":
        out.extend(_git_write_targets(tokens, directory))
    out.extend(_nested_write_targets(tokens, exe, args, directory, _depth=_depth))
    return out


def _drop_leading_options(remaining: list[str], value_options: frozenset[str]) -> None:
    while remaining and remaining[0].startswith("-"):
        option = remaining.pop(0)
        if option == "--":
            break
        if option in value_options and remaining:
            remaining.pop(0)


def _pnpm_generator_arguments(arguments: Sequence[str]) -> list[str]:
    remaining = list(arguments)
    _drop_leading_options(remaining, _PNPM_VALUE_OPTIONS)
    if remaining and remaining[0] == "run":
        remaining.pop(0)
        _drop_leading_options(remaining, _PNPM_VALUE_OPTIONS)
    return remaining


def _script_generator_arguments(executable: str, arguments: Sequence[str]) -> list[str]:
    remaining = list(arguments)
    is_python = bool(_PY_RE.fullmatch(executable))
    value_options = (
        _PYTHON_VALUE_OPTIONS if is_python else frozenset({"--cwd", "--directory"})
    )
    while remaining and remaining[0].startswith("-"):
        option = remaining.pop(0)
        if option == "--":
            break
        if option in {"-c", "--eval", "-e", "--print", "-p"}:
            return []
        if is_python and option == "-m":
            break
        if is_python and option.startswith("-m") and len(option) > len("-m"):
            return [option[len("-m") :], *remaining]
        if option in value_options and remaining:
            remaining.pop(0)
    return remaining


def _uv_generator_arguments(tokens: Sequence[str]) -> list[str]:
    uv_inv = _uv_invocation(tokens)
    if uv_inv is None or uv_inv[0] != "run":
        return []
    _, target_args, module_mode = _uv_run_split(uv_inv[2])
    if module_mode:
        return target_args
    return _generator_arguments(target_args) or target_args


def _generator_arguments(tokens: Sequence[str]) -> list[str]:
    """Locate the script/module/task position, never a matching data argument."""
    exe, args, _, _, _ = _unwrap(tokens)
    if not exe:
        return []
    if exe == "uv":
        return _uv_generator_arguments(tokens)
    if exe == "pnpm":
        return _pnpm_generator_arguments(args)
    if exe in _DIRECT_GEN_SCRIPTS:
        return [exe, *args]
    if exe in {"node", "bash", "sh", "task"} or _PY_RE.fullmatch(exe):
        return _script_generator_arguments(exe, args)
    return []


def _codegen_write_targets(tokens: Sequence[str]) -> tuple[str, ...]:
    arguments = _generator_arguments(tokens)
    return generator_write_targets(arguments) if arguments else ()


_RUNNER_MUTATION_SUBS = frozenset(
    {"add", "install", "i", "remove", "rm", "update", "up", "sync", "lock"}
)


def _consume_runner_dir_flag(
    runner_name: str, clean: Sequence[str], index: int, directory: Path
) -> tuple[int, Path] | None:
    argument = clean[index]
    dir_flags = (
        {"--cwd", "--directory"} if runner_name == "uv" else {"--cwd", "--dir", "-C"}
    )
    if argument in dir_flags:
        if index + 1 >= len(clean):
            raise ValueError(f"{argument} needs an explicit directory")
        return index + 2, (directory / clean[index + 1]).resolve()
    if argument.startswith(("--cwd=", "--directory=", "--dir=")):
        return index + 1, (directory / argument.split("=", 1)[1]).resolve()
    if runner_name == "pnpm" and argument.startswith("-C") and argument != "-C":
        return index + 1, (directory / argument.removeprefix("-C")).resolve()
    if runner_name == "uv" and argument.startswith("--project"):
        raise ValueError("Use tool workdir instead of an ambiguous project override")
    return None


def _consume_uv_run_boundary(
    clean: Sequence[str], index: int, normalized: list[str]
) -> int | None:
    argument = clean[index]
    if argument.startswith("--script="):
        normalized.append(argument)
        return index + 1
    if argument in {"--script", "-m", "--module"}:
        normalized.append(argument)
        if index + 1 < len(clean):
            normalized.append(clean[index + 1])
            return index + 2
        return index + 1
    return None


def _runner_directory(tokens: list[str], directory: Path) -> tuple[list[str], Path]:
    clean = _strip_redirections(tokens)
    index = next(
        (
            value
            for name in ("pnpm", "uv")
            if (value := _executable_index(clean, name)) is not None
        ),
        None,
    )
    if index is None:
        return clean, directory
    runner_name = Path(clean[index]).name
    value_flags = _UV_VALUE_OPTIONS if runner_name == "uv" else _PNPM_VALUE_OPTIONS
    normalized = clean[: index + 1]
    mutation = False
    in_uv_run = False
    index += 1
    while index < len(clean):
        argument = clean[index]
        if argument == "--":
            normalized.append(argument)
            index += 1
            break
        if (
            runner_name == "uv"
            and in_uv_run
            and (stop_at := _consume_uv_run_boundary(clean, index, normalized))
            is not None
        ):
            index = stop_at
            break
        if (
            consumed := _consume_runner_dir_flag(runner_name, clean, index, directory)
        ) is not None:
            index, directory = consumed
            continue
        normalized.append(argument)
        if argument in value_flags and index + 1 < len(clean):
            normalized.append(clean[index + 1])
            index += 2
            continue
        index += 1
        in_uv_run = in_uv_run or (runner_name == "uv" and argument == "run")
        mutation = mutation or argument in _RUNNER_MUTATION_SUBS
        if not mutation and argument != "run" and not argument.startswith("-"):
            break
    normalized.extend(clean[index:])
    return normalized, directory


def _resolve_repo_root(directory: Path, fallback_root: Path) -> Path:
    try:
        return git_root(directory)
    except (OSError, subprocess.SubprocessError):
        resolved_fallback = fallback_root.resolve()
        return (
            resolved_fallback
            if directory.resolve().is_relative_to(resolved_fallback)
            else directory.resolve()
        )


def _lockfile_write_targets(invocation: Sequence[str], repo_root: Path) -> list[str]:
    exe, args, _, _, _ = _unwrap(invocation)
    if exe == "uv":
        uv_inv = _uv_invocation(invocation)
        if uv_inv is None or uv_inv[0] not in {"add", "remove", "lock", "sync", "run"}:
            return []
        uv_sub, global_opts, sub_args = uv_inv
        if uv_sub == "run":
            run_opts, _, _ = _uv_run_split(sub_args)
            options = [*global_opts, *run_opts]
        else:
            options = [*global_opts, *sub_args]
        readonly = {"--locked", "--frozen"}
        if uv_sub == "run":
            readonly.add("--no-sync")
        if uv_sub == "lock":
            readonly.add("--check")
        return [] if readonly.intersection(options) else [str(repo_root / "uv.lock")]
    if exe == "pnpm":
        sub = _first_pos(args, _PNPM_VALUE_OPTIONS)
        if sub in {"add", "remove", "rm", "update", "up"} or (
            sub in {"install", "i"} and "--frozen-lockfile" not in args
        ):
            return [str(repo_root / "pnpm-lock.yaml")]
    return []


def _bash_write_paths(payload: dict[str, Any], root: Path) -> list[str]:
    paths: list[str] = []
    for raw_tokens, shell_directory in shell_commands(payload, root):
        # Shell opens redirections before env/runner changes cwd.
        paths.extend(
            str(shell_directory / target) for target in _redirection_targets(raw_tokens)
        )
        tokens = _strip_redirections(raw_tokens)
        if not tokens:
            continue
        env_cwd = env_directory(tokens, shell_directory)
        paths.extend(_direct_write_targets(tokens, env_cwd))
        invocation, runner_dir = _runner_directory(tokens, env_cwd)
        repo_root = _resolve_repo_root(runner_dir, root)
        paths.extend(_lockfile_write_targets(invocation, repo_root))
        paths.extend(str(repo_root / t) for t in _codegen_write_targets(invocation))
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
    if (
        path == "AGENTS.md"
        or path.endswith("/AGENTS.md")
        or path in _VALIDATED_DOC_PATHS
        or (path.startswith(".agents/skills/") and path.endswith(skill_ext))
    ):
        return "skills"
    if path.startswith((".agents/", ".codex/", ".zcode/", "tooling/agent_harness/")):
        return "harness"
    is_doc = path not in ("apps/web/DESIGN.md", "apps/web/PRODUCT.md") and (
        path.endswith((".md", ".rst"))
        or (path.startswith(("docs/", "deploy/")) and path.endswith(".txt"))
    )
    return "docs" if is_doc else None


def path_categories(path: str) -> set[str]:
    if path in _FRONTEND_GATE_PATHS:
        return {"web"}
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


def is_doc_or_skill_path(path: str) -> bool:
    """Return True iff ``path`` is plain docs or validated skill/guide prose."""
    return path_categories(path) in ({"docs"}, {"skills"})


def is_prose_path(path: str) -> bool:
    return path.endswith((".md", ".rst")) or is_doc_or_skill_path(path)


_FRONTEND_GATE_PATHS = frozenset(
    {
        "tooling/quality/frontend_gates.mjs",
        "tooling/quality/tests/frontend_gates.test.mjs",
    }
)


@dataclass(frozen=True)
class VerificationObligations:
    """Monotonic union of verification obligations owed by a set of changed paths."""

    backend_affected: bool = False
    backend_prod: bool = False
    web_affected: bool = False
    harness_validate: bool = False
    tooling_tests: frozenset[str] = frozenset()
    contract_gate: bool = False
    pit_gate: bool = False
    system_e2e: bool = False
    full_check_escalation: bool = False
    escalation_reasons: tuple[str, ...] = ()
    trigger_paths: tuple[str, ...] = ()

    def union(self, other: VerificationObligations) -> VerificationObligations:
        """Return the monotonic least upper bound of two obligation sets."""
        be = self.backend_affected or other.backend_affected
        web = self.web_affected or other.web_affected
        return VerificationObligations(
            backend_affected=be,
            backend_prod=self.backend_prod or other.backend_prod,
            web_affected=web,
            harness_validate=self.harness_validate or other.harness_validate,
            tooling_tests=self.tooling_tests | other.tooling_tests,
            contract_gate=self.contract_gate or other.contract_gate,
            pit_gate=self.pit_gate or other.pit_gate,
            system_e2e=self.system_e2e or other.system_e2e or (be and web),
            full_check_escalation=(
                self.full_check_escalation or other.full_check_escalation
            ),
            escalation_reasons=tuple(
                sorted(set(self.escalation_reasons) | set(other.escalation_reasons))
            ),
            trigger_paths=tuple(
                sorted(set(self.trigger_paths) | set(other.trigger_paths))
            ),
        )

    def covers(self, other: VerificationObligations) -> bool:
        """Return True iff self satisfies every obligation required by other."""
        return (
            (not other.backend_affected or self.backend_affected)
            and (not other.backend_prod or self.backend_prod)
            and (not other.web_affected or self.web_affected)
            and (not other.harness_validate or self.harness_validate)
            and other.tooling_tests <= self.tooling_tests
            and (not other.contract_gate or self.contract_gate)
            and (not other.pit_gate or self.pit_gate)
            and (not other.system_e2e or self.system_e2e)
            and (not other.full_check_escalation or self.full_check_escalation)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend_affected": self.backend_affected,
            "backend_prod": self.backend_prod,
            "web_affected": self.web_affected,
            "harness_validate": self.harness_validate,
            "tooling_tests": sorted(self.tooling_tests),
            "contract_gate": self.contract_gate,
            "pit_gate": self.pit_gate,
            "system_e2e": self.system_e2e,
            "full_check_escalation": self.full_check_escalation,
            "escalation_reasons": list(self.escalation_reasons),
            "trigger_paths": list(self.trigger_paths),
        }


def _non_plain_mode_reasons(
    paths: Sequence[str], root: Path, *, prose_only: bool = False
) -> tuple[tuple[str, ...], bool]:
    """Return (reasons, git_error) for non-100644 modes or symlinks on ``paths``."""
    targets = [p for p in paths if is_prose_path(p)] if prose_only else list(paths)
    if not targets:
        return (), False
    reasons: set[str] = set()
    for p in targets:
        cand = root / p
        if cand.is_symlink() or (cand.is_file() and cand.stat().st_mode & 0o111):
            reasons.add(f"non-plain file mode or symlink on {p}")
    if not prose_only and not (root / ".git").exists():
        return tuple(sorted(reasons)), False
    res = _git(root, "ls-files", "--stage", "-z", "--", *targets)
    git_err = res.returncode != 0
    if git_err:
        reasons.add("unable to verify git index file modes")
    else:
        for rec in res.stdout.split(b"\0"):
            if rec and not rec.startswith(b"100644 "):
                path_part = rec.split(b"\t", 1)[-1].decode("utf-8", errors="replace")
                reasons.add(f"non-100644 git mode on {path_part}")
    return tuple(sorted(reasons)), git_err


def _escalating_obligations(
    path: str, cats: set[str]
) -> VerificationObligations | None:
    if path.startswith("tests/"):
        return VerificationObligations(
            system_e2e=True,
            full_check_escalation=True,
            escalation_reasons=(f"system/root test path: {path}",),
            trigger_paths=(path,),
        )
    if "root" in cats:
        return VerificationObligations(
            full_check_escalation=True,
            escalation_reasons=(f"root config or workflow path: {path}",),
            trigger_paths=(path,),
        )
    if "harness" in cats:
        return VerificationObligations(
            harness_validate=True,
            full_check_escalation=True,
            escalation_reasons=(f"harness policy/code path: {path}",),
            trigger_paths=(path,),
        )
    if "unknown" in cats:
        return VerificationObligations(
            full_check_escalation=True,
            escalation_reasons=(f"unknown path: {path}",),
            trigger_paths=(path,),
        )
    return None


def _obligations_for_single_path(path: str) -> VerificationObligations:
    if path in _FRONTEND_GATE_PATHS:
        return VerificationObligations(
            web_affected=True,
            tooling_tests=frozenset({"frontend-gates"}),
            trigger_paths=(path,),
        )
    cats = path_categories(path)
    if cats == {"docs"}:
        return VerificationObligations()
    if cats == {"skills"}:
        return VerificationObligations(harness_validate=True, trigger_paths=(path,))
    if esc := _escalating_obligations(path, cats):
        return esc
    is_contract = "contract" in cats
    is_hr = "high-risk" in cats
    is_be_test = "backend-tests" in cats
    is_be_prod = (
        "backend" in cats
        or is_hr
        or (is_contract and path.startswith(("packages/", "apps/backend/")))
    )
    is_web = "web" in cats or (is_contract and path.startswith("apps/web/"))
    return VerificationObligations(
        backend_affected=is_be_prod or is_be_test,
        backend_prod=is_be_prod,
        web_affected=is_web,
        contract_gate=is_contract,
        pit_gate=is_hr,
        system_e2e=is_contract,
        trigger_paths=(path,),
    )


def compute_obligations(
    paths: Sequence[str], *, root: Path | None = None
) -> VerificationObligations:
    """Compute monotonic verification obligations as union across all paths."""
    acc = VerificationObligations()
    for p in paths:
        acc = acc.union(_obligations_for_single_path(p))
    if root is not None:
        mode_reasons, _ = _non_plain_mode_reasons(paths, root, prose_only=False)
        if mode_reasons:
            acc = acc.union(
                VerificationObligations(
                    full_check_escalation=True,
                    escalation_reasons=mode_reasons,
                )
            )
    return acc


def path_classes(paths: Sequence[str], *, root: Path | None = None) -> set[str]:
    classes = {c for p in paths for c in path_categories(p)}
    if root is not None:
        reasons, git_err = _non_plain_mode_reasons(paths, root, prose_only=True)
        if git_err:
            classes.add("unknown")
        elif reasons:
            classes.add("root")
    return classes


_BACKEND_DIFF_CLASSES = frozenset({"contract", "high-risk", "backend", "backend-tests"})


def _classify_backend_diff(nd: set[str]) -> str | None:
    if not (nd <= _BACKEND_DIFF_CLASSES):
        return None
    if {"contract", "high-risk"} <= nd:
        return "contract-high-risk"
    if "contract" in nd:
        return "contract"
    if "high-risk" in nd:
        return "high-risk"
    return "backend" if "backend" in nd else "backend-tests"


def classify_diff(paths: Sequence[str], *, root: Path | None = None) -> str:
    if not paths:
        return "none"
    nd = path_classes(paths, root=root) - {"docs"}
    if not nd:
        res = "docs"
    elif nd == {"skills"}:
        res = "skills"
    elif nd == {"harness"}:
        res = "harness"
    elif "unknown" in nd:
        res = "unknown"
    elif "root" in nd or ("harness" in nd and len(nd) > 1):
        res = "root"
    else:
        # Plain 100644 skills/AGENTS.md/validated docs compose monotonically with code
        # scopes (adding harness-validate) without forcing full-stack root escalation.
        core = nd - {"skills"}
        if "web" in core and core != {"web"}:
            res = "cross-stack"
        elif backend := _classify_backend_diff(core):
            res = backend
        else:
            res = next(iter(core)) if len(core) == 1 else "cross-stack"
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
        res = subprocess.run(
            ["git", *args],
            cwd=root,
            env=_clean_git_env(),
            capture_output=True,
            check=False,
        )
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
    ex = tuple(
        sorted(
            _ROOT_GATE_PATHS
            | _HR_EXACT
            | CONTRACT_PROVIDER_PATHS
            | _FRONTEND_GATE_PATHS
        )
    )
    return ex, tuple(sorted((*_HR_PREFIXES, *_CONTRACT_PREFIXES)))


def forbidden_package_manager_paths(root: Path) -> tuple[str, ...]:
    ps = repository_paths(root)
    return tuple(sorted(p for p in ps if is_forbidden_package_manager_path(p)))


TELEMETRY_REL = ".cache/ditto-agent-harness/telemetry.jsonl"
_TEL_K = frozenset(
    _csv(
        "candidate_frozen_at,command,dirty,duration_ms,event,"
        "evidence_ready_at,failed_stage,first_actionable_at,"
        "first_actionable_ms,head_sha,host,outcome,rule,"
        "selected_count,selection_ratio,source,stage_durations_ms,total_tests"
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
