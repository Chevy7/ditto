"""Pure command policy, write-target extraction, and diff classification.

Strictly Python 3.9+ stdlib only (no third-party imports, no 3.10+ runtime
syntax) so macOS system Python (/usr/bin/python3) can import it directly during
interactive hooks.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

try:
    from .lease import generator_write_targets, protected_resources
except ImportError:  # Direct script execution.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tooling.agent_harness.lease import (
        generator_write_targets,
        protected_resources,
    )

GIT_TIMEOUT_SECONDS = 0.5
PACKAGE_TEST_PARTS = 3
_PACKAGE_ROOT_DEPTH = 2  # "packages/<name>/" before the manifest filename
_BACKEND_TEST_PREFIX = ("apps", "backend", "tests")


def changed_paths(root: Path) -> list[str]:
    """Return every staged, unstaged, deleted, renamed, or untracked path."""
    result = subprocess.run(
        [
            "git",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--no-renames",
            "--",
        ],
        cwd=root,
        timeout=GIT_TIMEOUT_SECONDS,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            result.stderr.decode(errors="replace").strip()
            or "unable to capture git status"
        )
    paths: list[str] = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        if len(raw) < len(b"XY path") or raw[2:3] != b" ":
            raise RuntimeError("git status returned an unsupported record")
        paths.append(os.fsdecode(raw[3:]))
    return sorted(paths)


def git_root(start: Path | None = None) -> Path:
    """Resolve the repository root from any session subdirectory."""
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=start,
        timeout=GIT_TIMEOUT_SECONDS,
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(result.stdout.strip()).resolve()


def current_branch(root: Path) -> str:
    result = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=root,
        timeout=GIT_TIMEOUT_SECONDS,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def command_from_payload(payload: dict[str, Any]) -> str:
    """Extract a shell or patch command from either host's hook input."""
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        command = tool_input.get("command")
        if isinstance(command, str):
            return command
    command = payload.get("command")
    return command if isinstance(command, str) else ""


class _ShellWord(str):
    """Retain whether a redirection was syntax or quoted data."""

    redirect: bool = False


_SHELL_WORDS = re.compile(
    r"""(?:[^\s;&|<>"'\\]|\\.|"(?:[^"\\]|\\.)*"|'[^']*')+|&&|\|\||<<<|<<-?|>>?|[<;&|\n]"""
)
_ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=.*")
_ENV_VALUE_OPTIONS = frozenset({"-u", "--unset", "-C", "--chdir"})
_PIP_NAME = re.compile(r"^pip(?:\d+(?:\.\d+)*)?$")
_PYTHON_NAME = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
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
_BUN_VALUE_OPTIONS = frozenset({"-C", "--cwd", "-c", "--config"})
_GIT_COMMIT_VALUE_OPTIONS = frozenset(
    {
        "-m",
        "--message",
        "-F",
        "--file",
        "-C",
        "--reuse-message",
        "-c",
        "--reedit-message",
        "-t",
        "--template",
        "--author",
        "--date",
        "--cleanup",
        "--fixup",
        "--squash",
        "--trailer",
    }
)
_GIT_COMMIT_SHORT_VALUE_CHARS = frozenset({"m", "F", "C", "c", "t"})
_COPY_MOVE_VALUE_OPTIONS = {
    "cp": frozenset({"-S", "--suffix"}),
    "mv": frozenset({"-S", "--suffix"}),
    "install": frozenset(
        {"-g", "--group", "-m", "--mode", "-o", "--owner", "-S", "--suffix"}
    ),
}
_WEB_FORMAT_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".mjs", ".css", ".json"})
_WEB_FORMAT_EXCLUDED_PATHS = frozenset(
    {
        "apps/web/src/routeTree.gen.ts",
        "apps/web/src/types/api.d.ts",
    }
)
_WEB_FORMAT_EXCLUDED_PREFIXES = (
    "apps/web/src/api/generated/",
    "apps/web/node_modules/",
    "apps/web/dist/",
)


def _shell_source(command: str) -> str:
    """Quoted heredoc bodies are data, not shell invocations."""
    source: list[str] = []
    delimiter: str | None = None
    strip_tabs = False
    for line in command.splitlines(keepends=True):
        if delimiter is not None:
            ending = line.rstrip("\r\n")
            if (ending.lstrip("\t") if strip_tabs else ending) == delimiter:
                delimiter = None
            continue
        source.append(line)
        words = _SHELL_WORDS.findall(line)
        for index, word in enumerate(words):
            if word not in {"<<", "<<-"}:
                continue
            if index + 1 >= len(words) or words[index + 1][0] not in {"'", '"'}:
                raise ValueError(
                    "Use a quoted heredoc delimiter for reliable hook analysis"
                )
            delimiter = shlex.split(words[index + 1])[0]
            strip_tabs = word == "<<-"
    return "".join(source)


def _tokenized_segments(command: str) -> list[list[str]]:
    # Only recognize explicit invocations. Expansions are not evaluated.
    source = _shell_source(command)
    shlex.split(source)  # Reject malformed quoting instead of silently dropping it.
    words = _SHELL_WORDS.findall(source)
    segments: list[list[str]] = []
    tokens: list[str] = []
    for word in words:
        if word in {"&&", "||", ";", "&", "|", "\n"}:
            if tokens:
                segments.append(tokens)
                tokens = []
        else:
            for value in shlex.split(word):
                token = _ShellWord(value)
                token.redirect = word.startswith(">")
                tokens.append(token)
    if tokens:
        segments.append(tokens)
    syntax = words[:-1] if words and words[-1] == "\n" else words
    if any(segment[0] == "cd" for segment in segments) and any(
        word in {"|", "&", "||", ";", "\n"} for word in syntax
    ):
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
) -> tuple[int, str | None, bool] | None:
    """Consume one ``env`` option/assignment, or None when the command starts."""
    option = tokens[index]
    if option in {"-S", "--split-string"} or option.startswith("--split-string="):
        step = 2 if option in {"-S", "--split-string"} else 1
        return index + step, None, True
    if option in {"-C", "--chdir"} or option.startswith("--chdir="):
        if option.startswith("--chdir="):
            next_index, chdir_target = index + 1, option.split("=", 1)[1]
        elif index + 1 < len(tokens):
            next_index, chdir_target = index + 2, tokens[index + 1]
        else:
            raise ValueError(f"env {option} needs an explicit directory")
        return next_index, chdir_target, False
    if option in _ENV_VALUE_OPTIONS:
        return index + 2, None, False
    if option.startswith("--") or _ENV_ASSIGNMENT.fullmatch(option):
        return index + 1, None, False
    if option.startswith("-") and len(option) > 1:
        return _parse_env_short_cluster(option, tokens, index)
    return None


def _scan_env_options(tokens: Sequence[str], index: int) -> tuple[int, list[str], bool]:
    """Scan ``env`` flags/assignments -> (next_index, chdirs, uses_split_string)."""
    length = len(tokens)
    chdirs: list[str] = []
    uses_split = False
    while index < length:
        if tokens[index] == "--":
            return index + 1, chdirs, uses_split
        consumed = _consume_env_option(tokens, index)
        if consumed is None:
            break
        index, chdir, flag_split = consumed
        if chdir is not None:
            chdirs.append(chdir)
        uses_split = uses_split or flag_split
    return index, chdirs, uses_split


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


def _inspect_command_wrappers(
    tokens: Sequence[str],
) -> tuple[int | None, list[str], bool]:
    """Walk leading KEY=VAL, ``env``, and ``command`` wrappers."""
    index = 0
    length = len(tokens)
    chdirs: list[str] = []
    uses_split = False
    while index < length:
        token = tokens[index]
        if _ENV_ASSIGNMENT.fullmatch(token):
            index += 1
            continue
        name = Path(token).name
        if name == "env":
            index, env_chdirs, env_split = _scan_env_options(tokens, index + 1)
            chdirs.extend(env_chdirs)
            uses_split = uses_split or env_split
            continue
        if name == "command":
            next_index = _skip_command_options(tokens, index + 1)
            if next_index is None:
                return None, chdirs, uses_split
            index = next_index
            continue
        return index, chdirs, uses_split
    return None, chdirs, uses_split


def _strip_command_wrappers_index(tokens: Sequence[str]) -> int | None:
    """Return index of the invoked command after env assignments, env, and command."""
    index, _, uses_split = _inspect_command_wrappers(tokens)
    if uses_split:
        raise ValueError("env -S/--split-string is blocked; run the command directly")
    return index


def _strip_command_wrappers(tokens: Sequence[str]) -> tuple[str, list[str]] | None:
    """Strip leading KEY=VAL, env, and command wrappers and return (basename, args)."""
    index = _strip_command_wrappers_index(tokens)
    if index is None:
        return None
    return Path(tokens[index]).name, list(tokens[index + 1 :])


def env_directory(tokens: Sequence[str], directory: Path) -> Path:
    """Apply leading ``env -C/--chdir`` directory switches to ``directory``."""
    _, chdirs, _ = _inspect_command_wrappers(tokens)
    for target in chdirs:
        directory = (directory / target).resolve()
    return directory


def env_split_string_violation(tokens: Sequence[str]) -> bool:
    """Return True when a command invokes ``env -S/--split-string``."""
    _, _, uses_split = _inspect_command_wrappers(tokens)
    return uses_split


def _executable_index(tokens: Sequence[str], name: str) -> int | None:
    index = _strip_command_wrappers_index(tokens)
    return index if index is not None and Path(tokens[index]).name == name else None


def _first_positional(
    arguments: Sequence[str], value_options: frozenset[str] = frozenset()
) -> str:
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--":
            return arguments[index + 1] if index + 1 < len(arguments) else ""
        if arg in value_options:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        return arg
    return ""


def git_invocation(tokens: Sequence[str]) -> tuple[str, list[str]] | None:
    git_index = _executable_index(tokens, "git")
    if git_index is None:
        return None
    arguments = list(tokens[git_index + 1 :])
    index = 0
    while index < len(arguments) and arguments[index].startswith("-"):
        option = arguments[index]
        index += 2 if option in {"-C", "-c", "--git-dir", "--work-tree"} else 1
    subcommand = arguments[index] if index < len(arguments) else ""
    return subcommand, arguments[index + 1 :]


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


def _push_options_before_double_dash(arguments: Sequence[str]) -> list[str]:
    result: list[str] = []
    for arg in arguments:
        if arg == "--":
            break
        result.append(arg)
    return result


def _git_violation(tokens: Sequence[str], branch: str) -> str | None:
    invocation = git_invocation(tokens)
    if invocation is None:
        return None
    subcommand, arguments = invocation
    push_args = _push_options_before_double_dash(arguments)
    force = any(
        argument.startswith("--force")
        or (
            argument.startswith("-")
            and not argument.startswith("--")
            and "f" in argument[1:]
        )
        for argument in push_args
    )
    if subcommand == "push" and (
        force
        or "--mirror" in push_args
        or any(arg.startswith("+") for arg in arguments)
    ):
        return "force push is blocked; publish a normal branch update"
    if subcommand == "reset" and "--hard" in push_args:
        return "git reset --hard is blocked because it can discard work"
    if (subcommand == "commit" and _commit_has_no_verify(arguments)) or (
        subcommand == "push" and "--no-verify" in push_args
    ):
        return "--no-verify is blocked; fix or report the failing gate"
    if (branch == "main" and subcommand in {"commit", "push"}) or (
        subcommand == "push"
        and any(arg.split(":")[-1] in {"main", "refs/heads/main"} for arg in arguments)
    ):
        return "commit and push are blocked on main; create a feature branch"
    return None


def _is_dangerous_rm(tokens: Sequence[str]) -> bool:
    rm_index = _executable_index(tokens, "rm")
    if rm_index is None:
        return False
    flags: set[str] = set()
    for option in tokens[rm_index + 1 :]:
        if option == "--" or not option.startswith("-"):
            break
        if option == "--recursive":
            flags.add("r")
        elif option == "--force":
            flags.add("f")
        elif not option.startswith("--"):
            flags.update(option.lstrip("-"))
    return {"r", "f"}.issubset(flags)


def _javascript_package_violation(tokens: Sequence[str]) -> bool:
    stripped = _strip_command_wrappers(tokens)
    if stripped is None:
        return False
    executable, arguments = stripped
    if executable in {"npx", "pnpx"}:
        return True
    if executable == "corepack" and arguments:
        executable, arguments = Path(arguments[0]).name, arguments[1:]
    if executable not in {"npm", "pnpm", "yarn"}:
        return False
    mutation_commands = {
        "add",
        "ci",
        "dlx",
        "exec",
        "install",
        "remove",
        "rm",
        "uninstall",
        "update",
        "upgrade",
    }
    return _first_positional(arguments, _JS_VALUE_OPTIONS) in mutation_commands


def _python_m_pip_arguments(arguments: Sequence[str]) -> list[str] | None:
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg == "--" or arg.startswith("-c"):
            return None
        if arg == "-m":
            if index + 1 < len(arguments) and _PIP_NAME.fullmatch(arguments[index + 1]):
                return list(arguments[index + 2 :])
            return None
        if arg.startswith("-m"):
            module = arg[len("-m") :]
            return list(arguments[index + 1 :]) if _PIP_NAME.fullmatch(module) else None
        if arg in _PYTHON_VALUE_OPTIONS:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        return None
    return None


def _python_package_violation(tokens: Sequence[str]) -> bool:
    stripped = _strip_command_wrappers(tokens)
    if stripped is None:
        return False
    executable, arguments = stripped
    if _PIP_NAME.fullmatch(executable):
        return _first_positional(arguments, _PIP_VALUE_OPTIONS) in {
            "install",
            "uninstall",
        }
    if _PYTHON_NAME.fullmatch(executable):
        pip_args = _python_m_pip_arguments(arguments)
        return pip_args is not None and _first_positional(
            pip_args, _PIP_VALUE_OPTIONS
        ) in {"install", "uninstall"}
    mutations = {
        "pixi": {"add", "install", "lock", "remove", "run", "update", "upgrade"},
        "poetry": {"add", "remove", "install", "update"},
        "conda": {"install", "create", "remove", "update"},
        "mamba": {"install", "create", "remove", "update"},
    }
    allowed_set = mutations.get(executable)
    if allowed_set is None:
        return False
    return _first_positional(arguments) in allowed_set


def _segment_policy_violation(tokens: Sequence[str], branch: str) -> str | None:
    if env_split_string_violation(tokens):
        return "env -S/--split-string is blocked; run the command directly"
    if violation := _git_violation(tokens, branch):
        return violation
    if _is_dangerous_rm(tokens):
        return (
            "recursive forced deletion is blocked; "
            + "use an exact recoverable operation"
        )
    if _javascript_package_violation(tokens):
        return "non-Bun package execution is blocked; use the root Bun workspace"
    if _python_package_violation(tokens):
        return (
            "direct environment mutation is blocked; "
            + "use the repository uv bootstrap workflow"
        )
    return None


def policy_violation(command: str, branch: str) -> str | None:
    """Return a narrow, evidence-based command policy violation."""
    if not " ".join(command.split()):
        return None
    for tokens in _tokenized_segments(command):
        if violation := _segment_policy_violation(tokens, branch):
            return violation
    return None


def effective_cwd(payload: dict[str, Any], fallback: Path) -> Path:
    """Resolve tool overrides against the host session directory."""
    session = payload.get("cwd", str(fallback))
    if not isinstance(session, str) or not session:
        raise ValueError("hook cwd must be a nonempty path")
    directory = (fallback / session).resolve()
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        override = tool_input.get("workdir", tool_input.get("cwd"))
        if override is not None:
            if not isinstance(override, str) or not override:
                raise ValueError("tool cwd must be a nonempty path")
            directory = (directory / override).resolve()
    return directory


def _normalize_repository_path(raw: str, root: Path) -> str | None:
    path = Path(raw)
    candidate = path if path.is_absolute() else root / path
    try:
        candidate = candidate.resolve()
        relative = candidate.relative_to(root.resolve())
    except ValueError:
        return candidate.as_posix()
    except OSError:
        return None
    return relative.as_posix()


def _redirection_targets(tokens: Sequence[str]) -> tuple[str, ...]:
    targets: list[str] = []
    for index, token in enumerate(tokens):
        if isinstance(token, _ShellWord) and not token.redirect:
            continue
        if token in {">", ">>"} and index + 1 < len(tokens):
            targets.append(tokens[index + 1])
    return tuple(targets)


def _uv_invocation(
    tokens: Sequence[str],
) -> tuple[str, list[str], list[str]] | None:
    index = _executable_index(tokens, "uv")
    if index is None:
        return None
    rest = tokens[index + 1 :]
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
    module_mode = False
    cursor = 0
    while cursor < len(arguments) and arguments[cursor].startswith("-"):
        option = arguments[cursor]
        if option == "--":
            cursor += 1
            break
        if option.startswith("--script="):
            return options, [option.split("=", 1)[1], *arguments[cursor + 1 :]], True
        options.append(option)
        if option in {"-m", "--module", "--script"}:
            module_mode = True
        cursor += 2 if option in _UV_VALUE_OPTIONS else 1
    return options, list(arguments[cursor:]), module_mode


def _command_after_executable(tokens: Sequence[str], executable: str) -> str:
    if executable == "uv":
        invocation = _uv_invocation(tokens)
        return invocation[0] if invocation is not None else ""
    index = _executable_index(tokens, executable)
    if index is None:
        return ""
    value_options = _BUN_VALUE_OPTIONS if executable == "bun" else frozenset()
    return _first_positional(tokens[index + 1 :], value_options)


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
    stripped = _strip_command_wrappers(tokens)
    if stripped is None:
        return []
    executable, arguments = stripped
    if executable == "uv":
        return _uv_generator_arguments(tokens)
    if executable == "bun":
        return _bun_generator_arguments(arguments)
    if executable in {"node", "bash", "sh", "task"} or _PYTHON_NAME.fullmatch(
        executable
    ):
        return _script_generator_arguments(executable, arguments)
    return []


def _bun_generator_arguments(arguments: Sequence[str]) -> list[str]:
    remaining = list(arguments)
    while remaining and remaining[0].startswith("-"):
        option = remaining.pop(0)
        if option in {"-e", "--eval", "-p", "--print"}:
            return []
        if option in _BUN_VALUE_OPTIONS and remaining:
            remaining.pop(0)
    if remaining and remaining[0] == "run":
        remaining.pop(0)
        while remaining and remaining[0].startswith("-"):
            option = remaining.pop(0)
            if option in _BUN_VALUE_OPTIONS and remaining:
                remaining.pop(0)
    return remaining


def _script_generator_arguments(executable: str, arguments: Sequence[str]) -> list[str]:
    remaining = list(arguments)
    is_python = bool(_PYTHON_NAME.fullmatch(executable))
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


def _codegen_write_targets(tokens: Sequence[str]) -> tuple[str, ...]:
    arguments = _generator_arguments(tokens)
    if not arguments:
        return ()
    if arguments[0].endswith("/gen-api.sh") and "--write" in arguments:
        return (
            "apps/web/src/api/generated/operation-contracts.ts",
            "apps/web/src/api/generated/schema.d.ts",
        )
    return generator_write_targets(arguments)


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
    executable: str, arguments: Sequence[str], root: Path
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
        return [
            item
            for directory in target_dirs
            for item in (
                directory,
                *(str(Path(directory) / Path(source).name) for source in operands),
            )
        ]
    if not operands:
        return []
    destination = operands[-1]
    results = [destination]
    dest_path = (
        Path(destination) if Path(destination).is_absolute() else root / destination
    )
    if len(operands) > 1 and (
        destination.endswith("/") or destination in {".", ".."} or dest_path.is_dir()
    ):
        results.extend(
            str(Path(destination) / Path(source).name) for source in operands[:-1]
        )
    return results


def _direct_write_targets(tokens: Sequence[str], root: Path) -> tuple[str, ...]:
    candidates: list[str] = []
    for executable in ("cp", "install", "mv"):
        index = _executable_index(tokens, executable)
        if index is not None:
            candidates.extend(_copy_move_targets(executable, tokens[index + 1 :], root))
    tee_index = _executable_index(tokens, "tee")
    if tee_index is not None:
        candidates.extend(
            token for token in tokens[tee_index + 1 :] if not token.startswith("-")
        )
    sed_index = _executable_index(tokens, "sed")
    if sed_index is not None and any(
        argument == "--in-place" or argument.startswith("-i")
        for argument in tokens[sed_index + 1 :]
    ):
        candidates.extend(tokens[sed_index + 1 :])

    targets: set[str] = set()
    for candidate in candidates:
        normalized = _normalize_repository_path(candidate, root)
        if normalized is not None:
            targets.add(normalized)
    return tuple(sorted(targets))


def _mutates_bun_lock(tokens: Sequence[str]) -> bool:
    token_set = set(tokens)
    return _command_after_executable(tokens, "bun") in {
        "add",
        "install",
        "remove",
        "update",
    } and not ({"--frozen-lockfile", "--no-save"} & token_set)


def _known_command_write_targets(tokens: Sequence[str], root: Path) -> tuple[str, ...]:
    del root
    targets: set[str] = set()
    targets.update(_codegen_write_targets(tokens))
    if _mutates_bun_lock(tokens):
        targets.add("bun.lock")
    uv_inv = _uv_invocation(tokens)
    if uv_inv is not None and uv_inv[0] in {"add", "remove", "lock", "sync", "run"}:
        uv_command, global_options, sub_args = uv_inv
        if uv_command == "run":
            # Application arguments must never exempt uv's implicit lock write.
            run_options, _, _ = _uv_run_split(sub_args)
            options = [*global_options, *run_options]
        else:
            options = [*global_options, *sub_args]
        readonly = {"--locked", "--frozen"}
        if uv_command == "run":
            readonly.add("--no-sync")
        if uv_command == "lock":
            readonly.add("--check")
        if not readonly.intersection(options):
            targets.add("uv.lock")
    return tuple(sorted(targets))


def _runner_directory(tokens: list[str], directory: Path) -> tuple[list[str], Path]:
    index = next(
        (
            value
            for name in ("bun", "uv")
            if (value := _executable_index(tokens, name)) is not None
        ),
        None,
    )
    if index is None:
        return tokens, directory
    runner_name = Path(tokens[index]).name
    dir_flags = (
        {"--cwd", "--directory"}
        if runner_name == "uv"
        else {"--cwd", "--directory", "-C"}
    )
    value_flags = _UV_VALUE_OPTIONS if runner_name == "uv" else _BUN_VALUE_OPTIONS
    normalized = tokens[: index + 1]
    mutation = False
    index += 1
    while index < len(tokens):
        argument = tokens[index]
        if argument in dir_flags:
            if index + 1 >= len(tokens):
                raise ValueError(f"{argument} needs an explicit directory")
            directory = (directory / tokens[index + 1]).resolve()
            index += 2
            continue
        if argument.startswith(("--cwd=", "--directory=")):
            directory = (directory / argument.split("=", 1)[1]).resolve()
            index += 1
            continue
        if argument.startswith("--project"):
            raise ValueError(
                "Use tool workdir instead of an ambiguous project override"
            )
        normalized.append(argument)
        if argument in value_flags and index + 1 < len(tokens):
            normalized.append(tokens[index + 1])
            index += 2
            continue
        index += 1
        mutation = mutation or argument in {
            "add",
            "install",
            "remove",
            "update",
            "sync",
            "lock",
        }
        if not mutation and argument != "run" and not argument.startswith("-"):
            break
    normalized.extend(tokens[index:])
    return normalized, directory


def shell_commands(payload: dict[str, Any], root: Path) -> list[tuple[list[str], Path]]:
    """Recognize explicit directory changes; retain each invocation's directory."""
    directory = effective_cwd(payload, root)
    commands: list[tuple[list[str], Path]] = []
    for tokens in _tokenized_segments(command_from_payload(payload)):
        if tokens[0] == "cd":
            if len(tokens) != len(("cd", "directory")):
                raise ValueError("Use cd with one explicit directory")
            directory = (directory / tokens[1]).resolve()
        else:
            commands.append((tokens, directory))
    return commands


def git_directory(tokens: Sequence[str], directory: Path) -> Path:
    git_index = _executable_index(tokens, "git")
    if git_index is None:
        return directory
    index = git_index + 1
    while index < len(tokens) and tokens[index].startswith("-"):
        option = tokens[index]
        if option == "-C":
            if index + 1 >= len(tokens):
                raise ValueError("git -C needs a directory")
            directory = (directory / tokens[index + 1]).resolve()
        elif option.startswith("-C"):
            directory = (directory / option[len("-C") :]).resolve()
        elif option.startswith(("--git-dir", "--work-tree")):
            raise ValueError("Use git -C with an explicit worktree")
        index += 2 if option in {"-C", "-c"} else 1
    return directory


def _bash_write_paths(payload: dict[str, Any], root: Path) -> list[str]:
    paths: list[str] = []
    for tokens, shell_directory in shell_commands(payload, root):
        # The shell opens redirects before env/runner applies its own cwd.
        paths.extend(
            str(shell_directory / target) for target in _redirection_targets(tokens)
        )
        env_cwd = env_directory(tokens, shell_directory)
        invocation, directory = _runner_directory(tokens, env_cwd)
        paths.extend(
            str(directory / target)
            for target in _direct_write_targets(invocation, directory)
        )
        generated = _known_command_write_targets(invocation, directory)
        if generated:
            command_root = git_root(directory)
            paths.extend(str(command_root / target) for target in generated)
    return paths


def extract_edited_paths(payload: dict[str, Any], root: Path) -> list[str]:
    """Extract repository-relative paths from structured write tool payloads."""
    raw_paths: list[str] = []
    directory = effective_cwd(payload, root)
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        for key in ("file_path", "path"):
            value = tool_input.get(key)
            if isinstance(value, str):
                raw_paths.append(value)
        command = tool_input.get("command")
        if isinstance(command, str):
            if tool_name == "apply_patch":
                raw_paths.extend(
                    match.group(1).strip()
                    for match in re.finditer(
                        r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to):\s*(.+)$",
                        command,
                        re.MULTILINE,
                    )
                )
            elif tool_name == "Bash":
                raw_paths.extend(_bash_write_paths(payload, root))

    for key in ("file_path", "path"):
        value = payload.get(key)
        if isinstance(value, str):
            raw_paths.append(value)

    return sorted(
        {
            normalized
            for raw in raw_paths
            if (normalized := _normalize_repository_path(str(directory / raw), root))
            is not None
        }
    )


def extract_python_paths(payload: dict[str, Any], root: Path) -> list[Path]:
    """Extract edited Python files from host Edit/Write or Codex apply_patch."""
    return [
        root / path
        for path in extract_edited_paths(payload, root)
        if Path(path).suffix == ".py"
    ]


def is_web_format_target(relative_path: str) -> bool:
    """Whether a repo-relative path is eligible for Biome PostToolUse formatting."""
    return (
        relative_path.startswith("apps/web/")
        and Path(relative_path).suffix in _WEB_FORMAT_EXTENSIONS
        and relative_path not in _WEB_FORMAT_EXCLUDED_PATHS
        and not relative_path.startswith(_WEB_FORMAT_EXCLUDED_PREFIXES)
    )


def extract_web_format_paths(payload: dict[str, Any], root: Path) -> list[Path]:
    """Extract edited Web files eligible for Biome formatting."""
    paths: list[Path] = []
    for path in extract_edited_paths(payload, root):
        if is_web_format_target(path):
            paths.append(root / path)
            continue
        if (
            Path(path).is_absolute()
            and Path(path).suffix in _WEB_FORMAT_EXTENSIONS
            and "/apps/web/" in path
        ):
            paths.append(Path(path))
    return paths


def group_targets(paths: Sequence[str], root: Path) -> dict[Path, list[str]]:
    root = root.resolve()
    grouped: dict[Path, list[str]] = {}
    for raw in paths:
        target = (root / raw).resolve()
        target_root = root
        if not target.is_relative_to(root):
            parent = target.parent
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            try:
                target_root = git_root(parent)
            except (OSError, subprocess.SubprocessError):
                if any(
                    protected_resources((Path(*target.parts[index:]).as_posix(),))
                    for index in range(len(target.parts))
                ):
                    raise ValueError(
                        f"Cannot resolve protected target worktree: {target}"
                    ) from None
                target_root = parent
        grouped.setdefault(target_root, []).append(
            target.relative_to(target_root).as_posix()
        )
    return grouped


def _is_harness(path: str) -> bool:
    return path.startswith((".agents/", ".codex/", ".zcode/", "tooling/agent_harness/"))


def is_test(path: str) -> bool:
    """Whether a path belongs to a test tree (never matches src/test_*.py)."""
    return "/tests/" in path or path.startswith("tests/")


_ROOT_GATE_PATHS = {
    ".gitattributes",
    "tach.toml",
    "ty.tests.toml",
    ".pre-commit-config.yaml",
    "bun.lock",
    "bunfig.toml",
    "package.json",
    "Taskfile.yml",
    ".node-version",
    ".python-version",
    ".task-version",
    "uv.lock",
    "pyproject.toml",
}
_HIGH_RISK_PREFIXES = tuple(
    f"packages/{name}/"
    for name in (
        "backtest",
        "data",
        "execution",
        "features",
        "portfolio",
        "risk",
        "strategy",
    )
)
_HIGH_RISK_APPLICATION_PREFIXES = (
    "packages/application/src/ditto_application/builders/",
    "packages/application/src/ditto_application/processes/",
    "packages/application/src/ditto_application/queries/",
)
_HIGH_RISK_APPLICATION_PATHS = frozenset(
    f"packages/application/src/ditto_application/commands/{name}.py"
    for name in (
        "account_ledger",
        "backtest",
        "data_product_operations",
        "ingestion",
        "manual_attachments",
        "mutation_idempotency",
        "paper_account",
        "paper_session",
        "quality_check",
        "quality_reconciliation",
        "signals_v2",
        "strategy",
        "universe",
    )
)
_HIGH_RISK_BACKEND_PREFIXES = (
    "apps/backend/src/ditto_apps/api/routes/_strategy_v3_mappers",
    "apps/backend/src/ditto_apps/api/routes/account_ledger",
    "apps/backend/src/ditto_apps/api/routes/account_review",
    "apps/backend/src/ditto_apps/api/routes/backtest",
    "apps/backend/src/ditto_apps/api/routes/factor_lab",
    "apps/backend/src/ditto_apps/api/routes/instrument_risk",
    "apps/backend/src/ditto_apps/api/routes/markets_v2",
    "apps/backend/src/ditto_apps/api/routes/paper",
    "apps/backend/src/ditto_apps/api/routes/portfolio_",
    "apps/backend/src/ditto_apps/api/routes/review_cockpit",
    "apps/backend/src/ditto_apps/api/routes/risk_v2",
    "apps/backend/src/ditto_apps/api/routes/screener_v2",
    "apps/backend/src/ditto_apps/api/routes/signals_v2",
    "apps/backend/src/ditto_apps/api/routes/strategy",
    "apps/backend/src/ditto_apps/api/routes/today",
    "apps/backend/src/ditto_apps/models/account_ledger",
    "apps/backend/src/ditto_apps/models/account_review",
    "apps/backend/src/ditto_apps/models/backtest",
    "apps/backend/src/ditto_apps/models/factor_lab",
    "apps/backend/src/ditto_apps/models/markets_v2",
    "apps/backend/src/ditto_apps/models/paper",
    "apps/backend/src/ditto_apps/models/portfolio_",
    "apps/backend/src/ditto_apps/models/review_cockpit",
    "apps/backend/src/ditto_apps/models/signals_v2",
    "apps/backend/src/ditto_apps/models/strategy",
    "apps/backend/src/ditto_apps/models/today_v2",
)
_HIGH_RISK_BACKEND_PATHS = frozenset(
    {
        "apps/backend/src/ditto_apps/jobs/flows/backtest.py",
        "apps/backend/src/ditto_apps/jobs/flows/backtest_attempt.py",
        "apps/backend/src/ditto_apps/jobs/flows/materialization.py",
        "apps/backend/src/ditto_apps/jobs/paper_eod.py",
    }
)
CONTRACT_PROVIDER_PATHS = frozenset(
    {
        ".redocly.yaml",
        "apps/backend/src/ditto_apps/main.py",
        "apps/backend/src/ditto_apps/middleware.py",
        "apps/backend/src/ditto_apps/openapi_contract.py",
    }
)
_CONTRACT_PREFIXES = (
    "contracts/",
    "tooling/contracts/",
    "apps/backend/src/ditto_apps/api/",
    "apps/backend/src/ditto_apps/models/",
    "apps/web/src/api/",
    "apps/web/scripts/gen-api",
)


def _is_high_risk_path(path: str) -> bool:
    return (
        path in _HIGH_RISK_APPLICATION_PATHS
        or path in _HIGH_RISK_BACKEND_PATHS
        or path.startswith(
            (
                *_HIGH_RISK_PREFIXES,
                *_HIGH_RISK_APPLICATION_PREFIXES,
                *_HIGH_RISK_BACKEND_PREFIXES,
            )
        )
    )


def is_web_input(path: str) -> bool:
    return path.startswith(("apps/web/design/specs/",))


def _material_category(path: str) -> str | None:
    """Classify authored materials before generic source-code path rules."""
    if path.startswith(".agents/skills/") and path.endswith(
        (".md", ".rst", ".yaml", ".yml", ".toml", ".json", ".txt")
    ):
        return "skills"
    if _is_harness(path):
        return "harness"
    if is_web_input(path):
        return "web"
    if path.startswith("apps/backend/tests/fixtures/contracts/"):
        return "backend-tests"
    if path != "apps/web/DESIGN.md" and (
        path.endswith((".md", ".rst"))
        or (path.startswith("docs/") and path.endswith(".txt"))
    ):
        return "docs"
    return None


def path_categories(path: str) -> set[str]:
    if path in _ROOT_GATE_PATHS or path.startswith(".github/"):
        return {"root"}
    if category := _material_category(path):
        return {category}
    if _is_harness(path):
        return {"harness"}

    categories: set[str] = set()
    if path in CONTRACT_PROVIDER_PATHS or path.startswith(_CONTRACT_PREFIXES):
        categories.add("contract")
    if _is_high_risk_path(path):
        categories.add("backend-tests" if is_test(path) else "high-risk")
    elif not categories and path.startswith(
        ("packages/", "apps/backend/", "config/", "scripts/")
    ):
        categories.add("backend-tests" if is_test(path) else "backend")
    elif not categories and path.startswith("apps/web/"):
        categories.add("web")
    elif not categories and path.startswith("deploy/") and path.endswith(".txt"):
        categories.add("docs")
    return categories or {"unknown"}


def path_classes(paths: Sequence[str], *, root: Path | None = None) -> set[str]:
    classes = {category for path in paths for category in path_categories(path)}
    prose = [
        path
        for path in paths
        if path.endswith((".md", ".rst"))
        or path_categories(path) in ({"docs"}, {"skills"})
    ]
    if root is not None and prose:
        # Executable/symlink prose is an execution change, including deletions
        # and staged mode changes whose old form only survives in HEAD/index.
        for path in prose:
            candidate = root / path
            if candidate.is_symlink() or (
                candidate.is_file() and candidate.stat().st_mode & 0o111
            ):
                classes.add("root")
        for args in (("ls-files", "--stage", "-z"), ("ls-tree", "-rz", "HEAD")):
            result = subprocess.run(
                ["git", *args, "--", *prose],
                cwd=root,
                timeout=GIT_TIMEOUT_SECONDS,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                classes.add("unknown")
            elif any(
                record and not record.startswith(b"100644 ")
                for record in result.stdout.split(b"\0")
            ):
                classes.add("root")
    return classes


def _collapse_diff_classes(classes: set[str]) -> str:
    non_docs = classes - {"docs"}
    exact_level = {
        frozenset(): "docs",
        frozenset({"harness"}): "harness",
        frozenset({"contract", "high-risk"}): "contract-high-risk",
    }.get(frozenset(non_docs))
    if exact_level is not None:
        level = exact_level
    elif "unknown" in non_docs:
        level = "unknown"
    elif "root" in non_docs or (
        bool(non_docs & {"harness", "skills"}) and len(non_docs) > 1
    ):
        level = "root"
    elif "web" in non_docs and non_docs != {"web"}:
        level = "cross-stack"
    elif non_docs <= {"contract", "backend", "backend-tests"} and (
        "contract" in non_docs
    ):
        level = "contract"
    elif non_docs <= {"high-risk", "backend", "backend-tests"} and (
        "high-risk" in non_docs
    ):
        level = "high-risk"
    elif non_docs <= {"backend", "backend-tests"}:
        level = "backend" if "backend" in non_docs else "backend-tests"
    elif len(non_docs) == 1:
        level = next(iter(non_docs))
    else:
        level = "cross-stack"
    return level


def classify_diff(paths: Sequence[str], *, root: Path | None = None) -> str:
    """Map the full changed set to a fail-closed monorepo verification class."""
    if not paths:
        return "none"
    return _collapse_diff_classes(path_classes(paths, root=root))


def test_owner(path: str) -> str | None:
    parts = Path(path).parts
    if (
        len(parts) >= PACKAGE_TEST_PARTS
        and parts[0] == "packages"
        and parts[2] == "tests"
    ):
        return f"packages/{parts[1]}/tests"
    if (
        len(parts) >= len(_BACKEND_TEST_PREFIX)
        and parts[: len(_BACKEND_TEST_PREFIX)] == _BACKEND_TEST_PREFIX
    ):
        return "apps/backend/tests"
    if parts and parts[0] == "tests":
        return "tests"
    return None


def backend_owner(path: str) -> str | None:
    """Package owner of a backend-area path; prose and repo-level paths have none."""
    if path_categories(path) == {"docs"}:
        return None
    for prefix in ("packages/", "apps/backend/"):
        if path.startswith(prefix):
            return "/".join(path.split("/")[:2])
    return None


def is_package_manifest(path: str) -> bool:
    return (
        path.startswith(("packages/", "apps/backend/"))
        and path.count("/") == _PACKAGE_ROOT_DEPTH
        and path.rsplit("/", 1)[1] == "pyproject.toml"
    )
