"""PreToolUse anti-bypass, false-positive, cross-worktree, and host regressions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from tooling.agent_harness import interactive, policy, runner
from tooling.agent_harness.lease import (
    acquire_lease,
    release_lease,
)
from tooling.agent_harness.tests._git_helpers import git as _git
from tooling.agent_harness.tests._git_helpers import init_repo


def _is_denied(response: dict[str, object]) -> bool:
    specific = response.get("hookSpecificOutput")
    return (
        isinstance(specific, dict)
        and specific.get("hookEventName") == "PreToolUse"
        and specific.get("permissionDecision") == "deny"
    )


def _init_repo(root: Path, branch: str = "main") -> None:
    init_repo(root, branch, empty_commit=True)


def _invoke(root: Path, payload: object, event: str = "pre-tool") -> dict[str, object]:
    result = subprocess.run(
        [sys.executable, str(Path(interactive.__file__).resolve()), "--event", event],
        cwd=root,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return json.loads(result.stdout)


def _bash(root: Path, command: str, cwd: Path | None = None) -> dict[str, object]:
    return _invoke(
        root,
        {
            "cwd": str(cwd or root),
            "tool_name": "Bash",
            "tool_input": {"command": command},
        },
    )


def test_blocks_python_pip_uv_pip_and_pnpm_dlx_bypasses() -> None:
    blocked = (
        # Bypass 1: attached -mpip and Python value flags (-W / -X)
        "python3 -mpip install requests",
        "python3 -W ignore -mpip install requests",
        "python3 -X dev -m pip install requests",
        "python3.13 -mpip uninstall polars",
        # Bypass 2: pip global value options before subcommand
        "pip --timeout 10 install requests",
        "pip3 --retries 2 --proxy http://127.0.0.1:8080 install requests",
        "python3 -m pip --timeout 10 install requests",
        "python3 -mpip --cache-dir /tmp/c uninstall requests",
        # Bypass 3: uv pip mutations
        "uv pip install requests",
        "uv pip uninstall requests",
        "uv pip sync requirements.txt",
        "uv --directory . pip install requests",
        "uv pip --python /usr/bin/python3 install requests",
        # Bypass 4: pnpm dlx
        "pnpm dlx cowsay hi",
        "pnpm --dir apps/web dlx eslint .",
        "pnpm -C apps/web dlx vite",
        "corepack pnpm dlx cowsay hi",
    )
    for cmd in blocked:
        assert policy.policy_violation(cmd, "feat") is not None, cmd

    allowed = (
        "python3 -c 'import pip; print(pip.__file__)'",
        "python3 -- -mpip install foo",
        "uv pip list",
        "uv pip freeze",
        "pnpm exec vitest --version",
        "pnpm add left-pad",
    )
    for cmd in allowed:
        assert policy.policy_violation(cmd, "feat") is None, cmd


def test_rejects_unquoted_heredoc_fail_closed(tmp_path: Path) -> None:
    repo = tmp_path / "feat"
    _init_repo(repo, "feat")

    unquoted_cmds = (
        "cat <<EOF\n$(rm -rf /tmp/x)\nEOF",
        "cat <<-EOF\n\t$(git push --force)\n\tEOF",
        "cat <<\\EOF\nhello\nEOF",
    )
    for cmd in unquoted_cmds:
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(repo, cmd)), cmd
        assert _is_denied(
            interactive.pre_tool_decision(
                {"tool_name": "Bash", "tool_input": {"command": cmd}}, repo, "feat"
            )
        ), cmd

    # Quoted heredoc body is inert data, not shell execution.
    quoted = "cat <<'EOF'\n$(rm -rf /tmp/x)\ngit reset --hard\nEOF\n"
    assert policy.policy_violation(quoted, "feat") is None
    assert _bash(repo, quoted) == {}


def test_blocks_git_dir_work_tree_and_env_short_cluster_main_bypasses(
    tmp_path: Path,
) -> None:
    main_r, other = tmp_path / "main", tmp_path / "other"
    _init_repo(main_r, "main")
    _git(main_r, "worktree", "add", "-q", "-b", "feat", str(other))

    # Bypass 6: git --git-dir / --work-tree bypasses protected branch inspection
    for cmd in (
        f"git --git-dir={main_r}/.git commit -m bypass",
        f"git --git-dir {main_r}/.git commit -m bypass",
        f"git --work-tree={main_r} commit -m bypass",
        f"git --work-tree {main_r} commit -m bypass",
        "git -C",
    ):
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(other, cmd)), cmd

    # Bypass 7: bundled env short options (-iC, -C<dir>, -iS)
    for cmd in (
        f"env -iC {main_r} git commit -m bypass",
        f"env -C{main_r} git commit -m bypass",
        f"env -i -u HOME -C {main_r} git commit -m bypass",
        f"env -C {other} env -iC {main_r} git commit -m bypass",
        'env -iS "git push --force"',
        'env -uFOO -S "pip install x"',
    ):
        assert _is_denied(_bash(other, cmd)), cmd

    # Legitimate feature-worktree commit via env -iC is allowed.
    assert _bash(other, f"env -iC {other} git commit -m ok") == {}


def test_allows_git_commit_am_dash_n_message_without_false_positive() -> None:
    # False positive regression: -am followed by message '-n' must be ALLOWED.
    for safe_cmd in (
        "git commit -am '-n'",
        "git commit -am'-n'",
        "git commit -a -m '-n'",
        "git commit -s -am '-n'",
        "git commit -m '-n fix'",
        "git commit -m ok -- -n",
    ):
        assert policy.policy_violation(safe_cmd, "feat") is None, safe_cmd

    # True positives with -n / --no-verify must remain BLOCKED.
    for bad_cmd in (
        "git commit -anm 'bypass'",
        "git commit -nm 'bypass'",
        "git commit -am 'msg' -n",
        "git commit -am 'msg' --no-verify",
    ):
        assert policy.policy_violation(bad_cmd, "feat") is not None, bad_cmd


def test_uv_run_split_and_offline_flag_do_not_exempt_lock_writes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "feat"
    _init_repo(repo, "feat")

    # Bypass 8: script arg --no-sync and --offline alone must NOT exempt uv run.
    for mutating in (
        "uv run pytest --no-sync",
        "uv run -- python -m pytest --no-sync",
        "uv run --offline pytest",
        "uv run --with-requirements req.txt pytest",
        "uv sync --offline",
    ):
        assert _is_denied(_bash(repo, mutating)), mutating

    for readonly in (
        "uv run --no-sync pytest",
        "uv run --locked pytest",
        "uv run --frozen pytest",
        "uv sync --check --locked --offline",
        "uv lock --check",
    ):
        assert _bash(repo, readonly) == {}, readonly


def test_blocks_no_space_redirects_and_direct_file_write_commands(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "feat"
    _init_repo(repo, "feat")
    (repo / "contracts/openapi").mkdir(parents=True)

    # Bypass 9: no-space redirections and fd redirections
    for cmd in (
        "printf x >uv.lock",
        "printf x >>uv.lock",
        "printf x 1>uv.lock",
        "printf x 2>>pnpm-lock.yaml",
        "cat <<'EOF' >uv.lock\nx\nEOF",
    ):
        assert _is_denied(_bash(repo, cmd)), cmd

    # Quoted ">" is data, not a redirection.
    assert _bash(repo, "printf '>' uv.lock") == {}

    # Bypass 10: cp / mv / install / tee / sed -i targeting protected paths
    for cmd in (
        "cp /tmp/fake uv.lock",
        "cp -f /tmp/fake pnpm-lock.yaml",
        "cp -t . /tmp/uv.lock",
        "mv /tmp/fake uv.lock",
        "install -m 0644 /tmp/fake uv.lock",
        "tee uv.lock",
        "tee -a pnpm-lock.yaml",
        "sed -i 's/a/b/' uv.lock",
        "sed -i.bak 's/a/b/' pnpm-lock.yaml",
        "sed --in-place 's/a/b/' contracts/openapi/v1.json",
    ):
        assert _is_denied(_bash(repo, cmd)), cmd

    # Read-only sed (without -i/--in-place) is allowed.
    assert _bash(repo, "sed -n '1,5p' uv.lock") == {}


def test_pipeline_cd_isolation_and_cross_worktree_runner_lease_targets(
    tmp_path: Path,
) -> None:
    root, other = tmp_path / "main", tmp_path / "other"
    _init_repo(root, "main")
    _git(root, "worktree", "add", "-q", "-b", "feat", str(other))

    # Bypass 11a: cd inside pipeline / subshell must fail closed.
    assert _is_denied(_bash(root, f"cd {other} | cat; printf x > uv.lock"))
    assert _is_denied(_bash(root, f"cd {other}; printf x > uv.lock"))

    # Bypass 11b: uv --directory and pnpm -C / --dir target the runner worktree's lease,
    # while shell redirection `> uv.lock` still belongs to the shell's own cwd!
    acquire_lease(other, owner="fixture", task="review-regression")
    try:
        assert _bash(root, f"pnpm -C {other} run routes:generate") == {}
        assert _bash(root, f"pnpm --dir {other} add left-pad") == {}
        assert _bash(root, f"uv --directory {other} lock") == {}
        assert _bash(root, f"uv --directory={other} run pytest") == {}
        # Shell opens `> uv.lock` in `root` (unleased), NOT `other`!
        assert _is_denied(_bash(root, f"pnpm -C {other} run example > uv.lock"))
        assert _is_denied(
            _bash(root, f"uv --directory {other} run --no-sync pytest > uv.lock")
        )
        # Targeting unleased `root` must still be denied.
        assert _is_denied(_bash(root, f"pnpm -C {root} run routes:generate"))
        assert _is_denied(_bash(root, f"uv --directory {root} lock"))
    finally:
        release_lease(other)

    acquire_lease(root, owner="fixture", task="review-regression")
    try:
        assert _is_denied(_bash(root, f"pnpm -C {other} run routes:generate"))
        assert _is_denied(_bash(root, f"uv --directory {other} lock"))
        assert _bash(root, f"pnpm -C {root} run routes:generate") == {}
        assert _bash(root, f"uv --directory {root} lock") == {}
        assert _bash(root, f"pnpm -C {other} run example > uv.lock") == {}
    finally:
        release_lease(root)


def test_isolated_null_keyring_in_verification_children(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_environment.py").write_text(
        "def test_ok(): pass\n", "utf-8"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("uv", "task"):
        script = bin_dir / name
        script.write_text(
            f"#!{sys.executable}\nimport os, subprocess, sys\n"
            "assert os.environ['PYTHON_KEYRING_BACKEND'] == "
            "'keyring.backends.null.Keyring'\n"
            "subprocess.run([sys.executable, '-c', "
            "\"import keyring; assert keyring.get_password('fixture', "
            "'fixture') is None\"], check=True)\n",
            "utf-8",
        )
        script.chmod(0o755)
    with patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
        result = runner.run_verification(
            tmp_path, "backend-tests", ["tests/test_environment.py"]
        )
    assert result.ok, result.summary


@pytest.mark.skipif(os.name != "posix", reason="POSIX cancellation probe")
def test_host_cancellation_stops_formatter_descendants(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _init_repo(root, "feat")
    (root / "sample.py").write_text("value=1\n", "utf-8")
    executable = root / ".venv/bin/ruff"
    executable.parent.mkdir(parents=True)
    executable.write_text(
        f"#!{sys.executable}\nimport subprocess,sys,time\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', "
        '"import time; from pathlib import Path; time.sleep(1); '
        "Path('late-write').touch()\"])\n"
        "Path('child.pid').write_text(str(child.pid), 'utf-8')\n"
        "Path('ready').touch()\ntime.sleep(30)\n",
        "utf-8",
    )
    executable.chmod(0o755)
    with subprocess.Popen(
        [
            sys.executable,
            str(Path(interactive.__file__).resolve()),
            "--event",
            "post-tool",
        ],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            assert process.stdin is not None
            process.stdin.write(
                json.dumps(
                    {"tool_name": "Edit", "tool_input": {"file_path": "sample.py"}}
                )
            )
            process.stdin.close()
            deadline = time.monotonic() + 3
            while not (root / "ready").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert (root / "ready").exists()
            child_pid = int((root / "child.pid").read_text("utf-8"))
            process.terminate()
            assert process.wait(timeout=2) == 0
            assert process.stdout is not None
            assert "cancelled" in json.loads(process.stdout.read())["systemMessage"]
            exit_deadline = time.monotonic() + 2
            child_exited = False
            while time.monotonic() < exit_deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    child_exited = True
                    break
                time.sleep(0.01)
            assert child_exited, f"formatter descendant {child_pid} still alive"
            assert not (root / "late-write").exists()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)


def test_blocks_prefix_redirections_noclobber_subshells_and_heredoc_quote_smuggling(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "feat"
    _init_repo(repo, "feat")

    # Prefix redirections before dangerous commands.
    for cmd in (
        "</dev/null git push --force origin feat",
        ">/dev/null rm -rf build",
        "2>/dev/null pip install requests",
        "&>/dev/null npm install foo",
        "uv pip --color never install requests",
        "uv pip --directory . install requests",
        "(rm -rf build)",
        "(git push --force origin feat)",
        "echo '\n<<'EOF' '\ngit push --force origin feat\n",
        "echo '\n<<'EOF' '\nrm -rf build\n",
        'echo "\n<<"EOF" "\nrm -rf build\n',
    ):
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(repo, cmd)), cmd

    # Lease-protected mutations via prefix/noclobber/subshell/smuggled-quote redirects.
    for cmd in (
        "</dev/null uv lock",
        "echo hi >|uv.lock",
        "echo hi 1>|uv.lock",
        "<>uv.lock echo hi",
        ">uv.lock echo hi",
        "(uv lock)",
        "echo '\n<<'EOF' '\nprintf x > uv.lock\n",
        "corepack pnpm add left-pad",
        "corepack pnpm run routes:generate",
        "bash apps/web/scripts/gen-api.sh --write",
        "./apps/web/scripts/gen-api.sh --write",
    ):
        assert _is_denied(_bash(repo, cmd)), cmd

    # Safe controls remain allowed.
    for safe in (
        "uv pip --color never list",
        "echo '(safe)'",
        "bash apps/web/scripts/gen-api.sh",
    ):
        assert _bash(repo, safe) == {}, safe


def test_blocks_trailing_redirections_mv_protected_source_and_sed_inplace_variants(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "feat"
    _init_repo(repo, "feat")

    for cmd in (
        "cp /tmp/fake uv.lock >/dev/null",
        "mv /tmp/fake uv.lock 2>/dev/null",
        "mv uv.lock /tmp/bak",
        "mv -f uv.lock /tmp/bak",
        "mv -t /tmp/bak uv.lock",
        "sed --in-place=.bak 's/a/b/' uv.lock",
        "sed -Ei '' 's/a/b/' uv.lock",
        "sed -I '' 's/a/b/' uv.lock",
        "sed -EI '' 's/a/b/' uv.lock",
        "sed -ri 's/a/b/' uv.lock",
        "sed -ni '1p' uv.lock",
    ):
        assert _is_denied(_bash(repo, cmd)), cmd

    for safe in (
        "cp uv.lock /tmp/bak",
        "sed -e 's/a/b/' uv.lock",
        "sed -rn '1,5p' uv.lock",
    ):
        assert _bash(repo, safe) == {}, safe


def test_blocks_git_env_overrides_subshell_cd_and_uv_script_directory_boundary(
    tmp_path: Path,
) -> None:
    main_r, other = tmp_path / "main", tmp_path / "other"
    _init_repo(main_r, "main")
    _git(main_r, "worktree", "add", "-q", "-b", "feat", str(other))

    # GIT_DIR / GIT_WORK_TREE env overrides fail closed on git commands.
    for cmd in (
        f"GIT_DIR={main_r}/.git git commit -m x",
        f"GIT_WORK_TREE={main_r} git commit -m x",
        f"env GIT_DIR={main_r}/.git git commit -m x",
        f"env -i GIT_WORK_TREE={main_r} git commit -m x",
        f"(cd {main_r} && git commit -m x)",
    ):
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(other, cmd)), cmd

    # Unsetting GIT_DIR via env -u is safe on feature worktree.
    assert _bash(other, "env -u GIT_DIR git status") == {}

    # Lease held on `other`, NOT on `main_r`.
    acquire_lease(other, owner="fixture", task="boundary-regression")
    try:
        for cmd in (
            f"uv run --script=x.py --directory {other}",
            f"uv run --script x.py --directory {other}",
            f"uv run -- pytest --directory {other}",
            f"(cd {other}) && printf x > uv.lock",
            f"corepack pnpm -C {main_r} run routes:generate",
        ):
            assert _is_denied(_bash(main_r, cmd)), cmd

        # Legitimate corepack pnpm targeting leased worktree is allowed.
        assert _bash(main_r, f"corepack pnpm -C {other} run routes:generate") == {}
        assert _bash(main_r, f"corepack pnpm --dir {other} add left-pad") == {}
    finally:
        release_lease(other)


def test_blocks_mid_wrapper_redirections_and_heredoc_ansi_c_bypasses(
    tmp_path: Path,
) -> None:
    main_r, other = tmp_path / "main", tmp_path / "other"
    _init_repo(main_r, "main")
    _git(main_r, "worktree", "add", "-q", "-b", "feat", str(other))

    # Mid-command redirections inside wrapper prefixes must never hide commands.
    for cmd in (
        "corepack </dev/null npm install foo",
        "corepack </dev/null pnpm dlx evil",
        "env -u </dev/null FOO git push --force origin feat",
        "env -C </dev/null /tmp git push --force origin feat",
        "exec </dev/null -c git push --force origin feat",
    ):
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(other, cmd)), cmd

    # Cross-worktree chdir and lease checks remain active through mid-wrapper redirects.
    assert _is_denied(_bash(other, f"env -C </dev/null {main_r} git commit -m bypass"))
    assert _is_denied(_bash(other, "corepack </dev/null pnpm add left-pad"))

    # _executable_index matches the caller's token sequence even with redirects.
    raw_seg = policy._tokenized_segments("corepack </dev/null pnpm add left-pad")[0]
    exe_idx = policy._executable_index(raw_seg, "pnpm")
    assert exe_idx is not None
    assert raw_seg[exe_idx] == "pnpm"

    # Double-quoted heredoc delimiter escaping/composites and ANSI-C $'...' fail closed.
    for cmd in (
        'cat <<"EOF\\$"\nEOF$\nrm -rf build\nEOF\\$',
        'cat <<"EOF\\$"\nEOF$\nprintf x > uv.lock\nEOF\\$',
        'cat <<"EOF$x"\nbody\nEOF$x',
        'cat <<"EOF`x`"\nbody\nEOF`x`',
        "cat <<'EO''F'\nbody\nEOF",
        "echo $'\\'<<\"EOF\" ' #'\nrm -rf build\nEOF",
        "echo $'\\'<<\"EOF\" ' #'\nprintf x > uv.lock\nEOF",
        "echo $'\\'' && rm -rf build #'",
        "echo $\\\n'\\'<<\"EOF\" ' #'\nrm -rf build\nEOF",
    ):
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(other, cmd)), cmd

    # Safe literal controls remain allowed without false positives.
    for safe in (
        'cat <<"EOF"\n$(rm -rf /tmp/x)\nEOF\n',
        """rg "$'" tooling/agent_harness""",
        "cat <<'EOF'\necho $'\\'foo'\nEOF\n",
    ):
        assert policy.policy_violation(safe, "feat") is None, safe
        assert _bash(other, safe) == {}, safe


def test_local_192_high_frequency_shell_guards_and_validated_docs_routing(
    tmp_path: Path,
) -> None:
    """Cover local-192 high-frequency PreToolUse guards and validated-doc routing."""
    main_r, other = tmp_path / "main", tmp_path / "other"
    _init_repo(main_r, "main")
    _git(main_r, "worktree", "add", "-q", "-b", "feat", str(other))

    blocked_cmds = (
        # 1. Uppercase -R and GNU trailing-flag rm -rf
        "rm -Rf build",
        "rm -fR build",
        "rm build -rf",
        # 2. Sub-shells (incl. -c --), eval, timeout/nice/builtin, workspace runners
        'sh -c "git commit --no-verify -m bypass"',
        'sh -c -- "git commit --no-verify -m bypass"',
        'bash -lc "git push --force origin feat"',
        'bash -c -- "git push --force origin feat"',
        'zsh -c "pip install requests"',
        'eval "git push --force origin feat"',
        "timeout 5 git push --force origin feat",
        "nice -n 5 git push --force origin feat",
        "builtin command git commit -n -m bypass",
        "uv run --no-sync python -m pip install requests",
        "uv run --no-sync git push --force origin feat",
        "uv run -m pip install requests",
        "uv run --no-sync --module=pip install requests",
        "pnpm exec git push --force origin feat",
        # 3. Git config/env hook & alias escapes, global value opts, push --all
        "git -c core.hooksPath=/dev/null commit -m bypass",
        "git -ccore.hooksPath=/dev/null commit -m bypass",
        'git -c alias.p="push --force" p origin feat',
        "GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/dev/null'\" git commit -m bypass",
        "GIT_CONFIG_COUNT=1 git commit -m bypass",
        "git --namespace foo push --force origin feat",
        "git --attr-source HEAD push --force origin feat",
        "git push --all origin",
        # 4. Intra-chain switch to main (--conflict, attached flags, subdir)
        "git switch main && git commit -m bypass",
        "git checkout main && git push origin HEAD",
        "git switch --conflict merge main && git commit -m bypass",
        "git checkout --conflict diff3 main && git commit -m bypass",
        "git switch -cmain && git commit -m bypass",
        "git checkout -Bmain && git commit -m bypass",
        "git switch main && cd sub && git commit -m bypass",
        "git -C sub switch main && git commit -m bypass",
    )
    (other / "sub").mkdir()
    for cmd in blocked_cmds:
        assert policy.policy_violation(cmd, "feat") is not None, cmd
        assert _is_denied(_bash(other, cmd)), cmd

    # Standard branch creation from main must stay allowed (zero false positive).
    for main_safe in (
        "git checkout -b feat/new && git commit -m ok",
        "git switch -c feat/new && git commit -m ok",
    ):
        assert policy.policy_violation(main_safe, "main") is None, main_safe
        assert _bash(main_r, main_safe) == {}, main_safe

    # 5. Direct destructive operations and sub-shell redirects (incl. -c -- & cd)
    for lease_cmd in (
        "rm -f uv.lock",
        "unlink pnpm-lock.yaml",
        "truncate -s 0 uv.lock",
        "ln -sf /tmp/fake uv.lock",
        "dd if=/tmp/fake of=uv.lock",
        "git restore uv.lock",
        "git checkout -- pnpm-lock.yaml",
        'sh -c "printf x > uv.lock"',
        'sh -c -- "printf x > uv.lock"',
        'sh -c "cd sub && printf x > ../uv.lock"',
        "uv run --no-sync cp /tmp/fake uv.lock",
    ):
        assert _is_denied(_bash(other, lease_cmd)), lease_cmd

    # Safe controls must never false-positive.
    for safe_cmd in (
        "rm -f scratch.tmp",
        "rm -r empty_dir",
        'git commit -am "-n"',
        'sh -c "git status"',
        "uv run --no-sync pytest -q",
        "pnpm exec tsc --version",
        "git switch feat && git status",
        "git push origin feat",
    ):
        assert policy.policy_violation(safe_cmd, "feat") is None, safe_cmd
        assert _bash(other, safe_cmd) == {}, safe_cmd

    # Validated engineering docs route to "skills" so harness-validate always runs.
    for doc_path in (
        "CONTEXT.md",
        "docs/engineering/agent-harness.md",
        "docs/engineering/toolchain.md",
        "docs/engineering/testing.md",
    ):
        assert policy.path_categories(doc_path) == {"skills"}, doc_path
        assert policy.classify_diff([doc_path]) == "skills", doc_path
