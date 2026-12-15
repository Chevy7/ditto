"""Interactive host hooks, command policy, diff classification, and regressions."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import tooling.agent_harness.interactive as im
import tooling.agent_harness.policy as pm
import tooling.agent_harness.runner as rm
from tooling.agent_harness.lease import acquire_lease, release_lease

ROOT = pm.git_root(Path(__file__).resolve().parents[3])


def _denied(resp: dict[str, object]) -> bool:
    sp = resp.get("hookSpecificOutput")
    return (
        isinstance(sp, dict)
        and sp.get("hookEventName") == "PreToolUse"
        and sp.get("permissionDecision") == "deny"
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True)


def _init(root: Path, branch: str = "main") -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", branch)
    _git(root, "config", "user.email", "f@e")
    _git(root, "config", "user.name", "F")


def _commit(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8")
    _git(root, "add", rel)
    _git(root, "commit", "-qm", "f")
    return p


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}\n", "utf-8")
    path.chmod(0o755)
    return path


def _invoke(
    root: Path, payload: object, event: str = "pre-tool", host: str | None = None
) -> dict[str, object]:
    cmd = [sys.executable, str(Path(im.__file__).resolve()), "--event", event]
    if host:
        cmd.extend(["--host", host])
    data = payload if isinstance(payload, str) else json.dumps(payload)
    r = subprocess.run(
        cmd,
        cwd=root,
        input=data,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return json.loads(r.stdout)


def _bash(root: Path, cwd: Path, cmd: str) -> dict[str, object]:
    return _invoke(
        root, {"cwd": str(cwd), "tool_name": "Bash", "tool_input": {"command": cmd}}
    )


def _write(root: Path, fp: Path, cwd: Path | None = None) -> dict[str, object]:
    p: dict[str, object] = {"tool_name": "Write", "tool_input": {"file_path": str(fp)}}
    if cwd:
        p["cwd"] = str(cwd)
    return _invoke(root, p)


def test_path_extraction_resolves_relative_external_and_patch_targets(
    tmp_path: Path,
) -> None:
    root, ext = tmp_path.resolve(), pm.extract_python_paths
    p_sub = {"cwd": str(root / "sub"), "tool_input": {"file_path": "a.py"}}
    assert ext(p_sub, root) == [root / "sub/a.py"]
    p_ext = {"tool_input": {"file_path": str(root.parent / "x/a.py")}}
    assert ext(p_ext, root) == [root.parent / "x/a.py"]
    patch_cmd = (
        "*** Begin Patch\n*** Update File: a.py\n*** Add File: b.py\n"
        "*** Move to: c.py\n*** Update File: d.md\n*** End Patch"
    )
    p_pat = {"tool_name": "apply_patch", "tool_input": {"command": patch_cmd}}
    assert ext(p_pat, root) == [root / "a.py", root / "b.py", root / "c.py"]


def test_changed_paths_tracks_untracked_deletions_and_renames(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init(repo)
    f = _commit(repo, "old.py", "X = 1\n")
    (repo / "new.ts").write_text("export const x = 1;\n", "utf-8")
    assert pm.changed_paths(repo) == ["new.ts"]
    (repo / "new.ts").unlink()
    f.unlink()
    assert pm.changed_paths(repo) == ["old.py"]
    _git(repo, "checkout", "--", "old.py")
    _git(repo, "mv", "old.py", "moved.py")
    assert pm.changed_paths(repo) == ["moved.py", "old.py"]


def test_command_policy_blocks_unsafe_and_allows_safe_commands() -> None:
    for cmd in ("git commit -m x", "git -C . commit -m x"):
        assert pm.policy_violation(cmd, "main") is not None, cmd
    blocked_feat = (
        "git push origin feat --force-with-lease",
        "git push origin +HEAD:refs/heads/feat",
        "git push origin HEAD:main",
        "git reset --hard HEAD~1",
        "git commit --no-verify -m x",
        "git commit -nm x",
        "rm -rf build",
        "rm -r -f build",
        "python3 -m pip install foo",
        "env -i -u HOME pip3.13 install foo",
        "poetry add foo",
        "conda install foo",
        "npm install foo",
        "yarn install",
        "bun install",
        "bunx eslint .",
        "npx eslint .",
        "pnpx eslint .",
        "env FOO=1 command -p npm install foo",
        'env -S "git push --force"',
        'env --split-string="pip install x"',
        "cat <<-'EOF'\n\tdata\n\tEOF\ngit reset --hard",
        'git commit -m "a; b" --no-verify',
        'git commit -m "a\nb" -n',
        "cat <<'EOF' && git push --force origin feat\nhi\nEOF",
    )
    assert all(pm.policy_violation(c, "feat") is not None for c in blocked_feat)
    safe = (
        "task check",
        "git status --short",
        "git push origin feat",
        "git push -n origin feat",
        "git commit -m '-n fix'",
        "git commit -am '-n'",
        "git commit -m ok -- -n",
        "rg 'npm install' tooling/agent_harness",
        "printf 'hello; git reset --hard'",
        "cat <<'EOF'\ngit reset --hard\nEOF\n",
        "command -v npx",
        "command -V pnpx",
        "command -pv pip",
        "pnpm add foo",
    )
    assert all(pm.policy_violation(c, "feat") is None for c in safe)


def test_cross_worktree_policy_and_lease_enforcement(tmp_path: Path) -> None:
    main_r, other = tmp_path / "main", tmp_path / "other"
    _init(main_r, "main")
    _commit(main_r, "f.txt", "1\n")
    _git(main_r, "worktree", "add", "-q", "-b", "feat", str(other))
    assert _denied(_bash(other, other, f"env -C {main_r} git commit -m x"))
    assert not _denied(_bash(other, other, f"git -C {other} commit -m x"))
    assert _denied(_bash(other, other, f"git -C {main_r} commit -m x"))
    assert _denied(_write(main_r, other / "uv.lock", main_r))
    (other / "apps/web").mkdir(parents=True)
    (other / "packages/data").mkdir(parents=True)
    for sub_cmd in (
        "cd apps/web && pnpm add left-pad",
        "cd apps/web && pnpm run routes:generate",
        "cd apps/web && pnpm run gen:api --write",
        "cd packages/data && uv lock",
        "uv --directory . lock",
        "uv --project . add requests",
        "uv run pytest",
        "cat <<'EOF' > uv.lock\nx\nEOF",
    ):
        assert _denied(_bash(other, other, sub_cmd)), sub_cmd
    assert not _denied(_bash(other, other, "uv run --no-sync pytest"))
    acquire_lease(other, owner="f", task="t")
    try:
        assert _write(main_r, other / "uv.lock", main_r) == {}
        assert _denied(_write(main_r, main_r / "uv.lock", main_r))
    finally:
        release_lease(other)
    assert _write(main_r, tmp_path / "log.txt") == {}
    assert _denied(_write(main_r, tmp_path / "uv.lock"))


def test_diff_classification_handles_scopes_and_executable_prose(
    tmp_path: Path,
) -> None:
    api_r = "apps/backend/src/ditto_apps/api/routes"
    cases = {
        "docs": ["docs/architecture/overview.md"],
        "skills": [
            ".agents/skills/ditto-pit-safety/SKILL.md",
            "AGENTS.md",
            "packages/data/AGENTS.md",
            "docs/guide.md",
        ],
        "backend-tests": ["packages/data/tests/test_query.py"],
        "backend": ["apps/backend/src/ditto_apps/cli/main.py"],
        "web": ["apps/web/src/features/markets/index.ts"],
        "contract": ["contracts/openapi/v1.json"],
        "high-risk": ["packages/risk/src/ditto_risk/test_helper.py"],
        "contract-high-risk": [f"{api_r}/signals_v2_routes.py"],
        "cross-stack": [
            f"{api_r}/system.py",
            "apps/web/src/features/system/api/status.ts",
        ],
        "root": ["pyproject.toml"],
        "harness": [".codex/hooks.json", "tooling/agent_harness/interactive.py"],
        "unknown": ["unexpected/new-tool.conf"],
    }
    for exp, paths in cases.items():
        assert pm.classify_diff(paths) == exp, paths

    repo = tmp_path / "execprose"
    _init(repo)
    doc = _commit(repo, "packages/data/README.md", "prose\n")
    doc.write_text("v2\n", "utf-8")
    assert pm.classify_diff(pm.changed_paths(repo), root=repo) == "docs"
    doc.chmod(0o755)
    assert pm.classify_diff(pm.changed_paths(repo), root=repo) == "root"


def test_verification_commands_match_changed_scope(tmp_path: Path) -> None:

    vc = rm.verification_commands
    ct = [["task", "check"], ["task", "test-system"]]
    for lvl, paths, exp_cmds in (
        ("docs", ["README.md"], []),
        ("skills", [".agents/skills/registry.toml"], [["task", "harness-validate"]]),
        (
            "web",
            ["apps/web/src/a.ts"],
            [["task", "web-static-check"], ["task", "web-test"]],
        ),
        ("contract", ["contracts/openapi/v1.json"], ct),
    ):
        assert vc(lvl, paths, root=ROOT) == exp_cmds
    hr_p = [
        "packages/strategy/src/ditto_strategy/alpha/pipeline.py",
        "packages/data/README.md",
    ]
    hr = vc("high-risk", hr_p, root=ROOT)
    assert ["task", "pit"] in hr
    assert ["task", "backend-static"] in hr
    fast_c = next(c for c in hr if c[:3] == ["task", "test", "--"])
    assert "packages/strategy/tests" in fast_c
    assert "packages/data/tests" not in fast_c
    del_c = vc("backend-tests", ["packages/data/tests/test_gone.py"], root=tmp_path)
    assert any(
        "packages/data/tests" in " ".join(c) and "test_gone.py" not in " ".join(c)
        for c in del_c
    )
    fix_c = vc("backend-tests", ["apps/backend/tests/fixtures/x.json"], root=ROOT)
    assert any("apps/backend/tests" in " ".join(c) for c in fix_c)
    mix = ["packages/risk/src/ditto_risk/checks.py", "unexpected/x.conf"]
    assert ["task", "pit"] in vc(pm.classify_diff(mix), mix, root=ROOT)


def test_stop_gate_and_invalid_stdin(tmp_path: Path) -> None:
    repo = tmp_path / "h"
    _init(repo)
    _commit(repo, "t.txt", "1\n")

    def ok_v(*_a: object) -> rm.VerificationResult:
        return rm.VerificationResult(True, "ok")

    assert rm.verification_decision(repo, (), ok_v) == {}
    fail = rm.verification_decision(
        repo, ("AGENTS.md",), lambda *_a: rm.VerificationResult(False, "boom")
    )
    assert [fail["decision"], "boom" in fail["reason"]] == ["block", True]

    (repo / "bun.lock").write_text("x\n", "utf-8")
    blk = rm.verification_decision(repo, ("AGENTS.md",), ok_v)
    assert [blk["decision"], "bun.lock" in blk["reason"]] == ["block", True]
    (repo / "bun.lock").unlink()

    assert _denied(_invoke(repo, "{"))
    assert _denied(_invoke(repo, {"tool_name": "Write", "tool_input": {}}))
    _script(repo / ".venv/bin/ruff", "import time\ntime.sleep(30)")
    assert "decision" not in _invoke(repo, {"stop_hook_active": False}, "stop")


def test_post_edit_formatting_and_timeout_cancellation(tmp_path: Path) -> None:
    repo = tmp_path / "h"
    _init(repo)
    ruff, sub = repo / ".venv/bin/ruff", repo / "sub"
    ruff.parent.mkdir(parents=True)
    sub.mkdir()
    (sub / "s.py").write_text("x=[1,2]\n", "utf-8")
    shutil.copyfile(Path(sys.executable).parent / "ruff", ruff)
    ruff.chmod(0o755)
    pay = {
        "cwd": str(repo),
        "tool_name": "Edit",
        "tool_input": {"workdir": str(sub), "file_path": "s.py"},
    }
    assert _invoke(repo, {**pay, "is_error": True}, "post-tool") == {}
    assert (sub / "s.py").read_text("utf-8") == "x=[1,2]\n"
    assert _invoke(repo, pay, "post-tool") == {}
    assert (sub / "s.py").read_text("utf-8") == "x = [1, 2]\n"

    for rel in ("apps/web/src/sample.tsx", "apps/web/src/routeTree.gen.ts"):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("export const x=1;\n", "utf-8")
    mark = repo / "biome.log"
    biome_body = (
        "import pathlib,sys\n"
        f"pathlib.Path({str(mark)!r}).write_text(' '.join(sys.argv[1:]))"
    )
    _script(repo / "apps/web/node_modules/.bin/biome", biome_body)
    assert im.post_edit(
        {"tool_input": {"file_path": "apps/web/src/sample.tsx"}}, repo
    ).ok
    assert "src/sample.tsx" in mark.read_text("utf-8")
    mark.unlink()
    gen_p = {"tool_input": {"file_path": "apps/web/src/routeTree.gen.ts"}}
    assert im.post_edit(gen_p, repo).ok
    assert not mark.exists()

    late = repo / "late-child"
    child = (
        f"import time; from pathlib import Path; "
        f"time.sleep(0.8); Path({str(late)!r}).touch()"
    )
    ruff_body = (
        "import subprocess,sys,time\n"
        f"subprocess.Popen([sys.executable,'-c',{child!r}])\ntime.sleep(30)"
    )
    _script(ruff, ruff_body)
    with patch.object(im, "FORMAT_TIMEOUT_SECONDS", 0.2):
        assert not im.post_edit({"tool_input": {"file_path": "sub/s.py"}}, repo).ok
    time.sleep(0.9)
    assert not late.exists()

    with (
        patch.object(sys, "stdout", io.StringIO()) as out,
        patch.object(pm, "git_root", return_value=repo),
        patch.object(pm, "changed_paths", side_effect=RuntimeError("git status boom")),
    ):
        assert rm.main(["--event", "check-changed"]) == 1
        assert "git status boom" in out.getvalue()
    assert (
        rm.sanitized_environment(repo)["PYTHON_KEYRING_BACKEND"]
        == "keyring.backends.null.Keyring"
    )


def test_hook_telemetry_host_redaction_and_truncation(tmp_path: Path) -> None:
    t_repo = tmp_path / "tel"
    _init(t_repo, "feat")
    _commit(t_repo, "a.py", "X = 1\n")
    payload = {
        "cwd": str(t_repo),
        "tool_name": "Bash",
        "tool_input": {"command": "git push --force origin feat"},
    }
    assert _denied(_invoke(t_repo, payload, "pre-tool", host="zcode"))
    tf = t_repo / pm.TELEMETRY_REL
    t_raw = tf.read_text("utf-8")
    rec = json.loads(t_raw.splitlines()[-1])
    keys = ("source", "host", "event", "outcome", "rule")
    exp = ["hook", "zcode", "pre-tool", "deny", "bash-policy"]
    assert [rec[k] for k in keys] == exp
    assert "git push --force" not in t_raw
    for i in range(15):
        rec_i = {"source": "hook", "event": f"e{i}", "outcome": "ok", "rule": "x" * 60}
        pm.record_telemetry(t_repo, rec_i, max_lines=10, max_bytes=260)
    assert tf.stat().st_size <= 260
    pm.record_telemetry(t_repo, {"source": "hook", "event": "bad", "rule": object()})

    def emit_c(idx: int) -> None:
        rec_c = {"source": "hook", "event": f"c{idx}", "outcome": "ok"}
        pm.record_telemetry(t_repo, rec_c, max_lines=12, max_bytes=1024)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(emit_c, range(24)))
    assert all(
        isinstance(json.loads(ln), dict) for ln in tf.read_text("utf-8").splitlines()
    )
    with (
        patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
        patch.object(sys, "stdout", io.StringIO()) as hout,
        patch.object(pm, "record_telemetry", side_effect=TimeoutError("deadline")),
    ):
        assert im.main(["--host", "zcode", "--event", "pre-tool"]) == 0
    lines_out = [ln for ln in hout.getvalue().splitlines() if ln.strip()]
    assert [len(lines_out), _denied(json.loads(lines_out[0]))] == [1, True]
