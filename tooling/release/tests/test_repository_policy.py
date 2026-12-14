"""Executable repository delivery and supply-chain policy tests."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from tooling.release import artifact_gate

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"
LOCAL_ACTIONS = ROOT / ".github" / "actions"
PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _workflow(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((WORKFLOWS / name).read_text())
    assert isinstance(loaded, dict)
    if True in loaded and "on" not in loaded:
        loaded["on"] = loaded.pop(True)
    return loaded


def _dependencies(task: dict[str, Any]) -> set[str]:
    return {command["task"] for command in task["cmds"] if isinstance(command, dict)}


def _command(task: dict[str, Any]) -> str:
    return " && ".join(command for command in task["cmds"] if isinstance(command, str))


def test_ci_runs_parallel_semantic_jobs_and_has_fail_closed_gate() -> None:
    workflow = _workflow("ci.yml")
    triggers = workflow["on"]
    assert set(triggers) >= {"pull_request", "push", "merge_group"}
    assert triggers["push"]["branches"] == ["main"]
    assert triggers["pull_request"]["branches"] == ["main"]
    assert all("paths" not in value for value in triggers.values() if value)
    # 周度全量强制移深度层（#538）：快速门不排程。
    assert "schedule" not in triggers

    jobs = workflow["jobs"]
    assert set(jobs["ci-gate"]["needs"]) == set(jobs) - {"ci-gate"}
    assert jobs["ci-gate"]["if"] == "${{ always() }}"
    assert "required" in jobs["repository-policy"]["outputs"]
    assert "deep" in jobs["repository-policy"]["outputs"]
    for name, job in jobs.items():
        if name not in {"ci-gate", "repository-policy"}:
            assert "repository-policy" in job["needs"]
            assert name in job["if"]

    deep = _workflow("deep-ci.yml")
    deep_triggers = deep["on"]
    assert {"pull_request", "push", "schedule", "workflow_dispatch"} <= set(
        deep_triggers
    )
    deep_jobs = deep["jobs"]
    assert "deep-web-build" in deep_jobs
    assert deep_jobs["deep-web-build"]["needs"] == "repository-policy"
    assert (
        deep_jobs["deep-web-build"]["if"]
        == "${{ needs.repository-policy.outputs.needs-deep-web-build == 'true' }}"
    )
    assert set(deep_jobs["deep-gate"]["needs"]) == set(deep_jobs) - {
        "deep-gate",
        "freeze-manager",
    }
    assert deep_jobs["deep-gate"]["if"] == "${{ always() }}"
    for name, job in deep_jobs.items():
        if name not in {
            "deep-gate",
            "freeze-manager",
            "repository-policy",
            "deep-web-build",
        }:
            needs = job["needs"]
            needs_set = {needs} if isinstance(needs, str) else set(needs)
            assert "repository-policy" in needs_set
            if name in {"system-e2e", "container-smoke"}:
                assert "deep-web-build" in needs_set
            assert name in job["if"]

    deep_policy_steps = json.dumps(deep_jobs["repository-policy"]["steps"])
    assert "tested-commit-deep-" in deep_policy_steps
    assert "DEEP_EVIDENCE" in deep_policy_steps


def test_merge_freeze_backstops_the_async_deep_layer() -> None:
    """#538 兜底三件套之 merge freeze：深度层红期间快速门拒绝新合并."""
    ci_workflow = _workflow("ci.yml")
    freeze_check = next(
        step
        for step in ci_workflow["jobs"]["ci-gate"]["steps"]
        if step.get("name") == "Merge freeze check (deep layer red on main)"
    )
    script = freeze_check["run"]
    assert "DEEP_LAYER_MERGE_FREEZE" in script
    # 200=冻结、404=放行、403 与其余非 404 状态均 fail-closed（PAT 已就位）。
    for case in ("200)", "404)", "403)", "*)"):
        assert case in script
    assert "::warning::" not in script
    branch_403 = script.split("403)", maxsplit=1)[1].split(";;", maxsplit=1)[0]
    assert "exit 1" in branch_403

    deep = _workflow("deep-ci.yml")
    manager = deep["jobs"]["freeze-manager"]
    assert manager["permissions"] == {"actions": "write", "contents": "read"}
    assert "always()" in manager["if"]
    assert "github.event_name != 'pull_request'" in manager["if"]
    assert "github.ref == 'refs/heads/main'" in manager["if"]
    assert "deep-gate" in manager["needs"]
    manager_script = manager["steps"][0]["run"]
    assert "DEEP_LAYER_MERGE_FREEZE" in manager_script
    assert "lanes=" in manager_script


def _run_freeze_manager(
    monkeypatch: pytest.MonkeyPatch,
    needs: dict[str, dict[str, str]],
    deep_result: str,
    stub_states: dict[str, list],
    *,
    selected_deep: list[str] | None = None,
    all_deep: list[str] | None = None,
    run_id: str = "10",
    sha: str = "s" * 8,
) -> tuple[int, str]:
    """Run the freeze-manager python body against a stubbed variables/compare API."""
    from tooling.agent_harness.ci import DEEP_JOBS

    workflow = _workflow("deep-ci.yml")
    script = workflow["jobs"]["freeze-manager"]["steps"][0]["run"]
    body = script.split("<<'PY'\n", 1)[1].rsplit("\n          PY", 1)[0]
    stub = (
        "import json as _json, os as _os, time as _time, urllib.error, urllib.request\n"
        "_time.sleep = lambda _s: None\n"
        "_STATES = _json.loads(_os.environ['STUB_STATES'])\n"
        "_VAR_STORE = None\n"
        "class _Resp:\n"
        "    def __init__(self, code, payload):\n"
        "        self.status, self._payload = code, _json.dumps(payload).encode()\n"
        "    def read(self): return self._payload\n"
        "    def __enter__(self): return self\n"
        "    def __exit__(self, *a): return False\n"
        "def _pop_entry(key):\n"
        "    entry = _STATES.get(key)\n"
        "    if isinstance(entry, list) and entry and isinstance(entry[0], list):\n"
        "        return entry.pop(0) if len(entry) > 1 else entry[0]\n"
        "    return entry\n"
        "def _http_err(url, code):\n"
        "    return urllib.error.HTTPError(url, code, 'stub', {}, None)\n"
        "def _fake_urlopen(request):\n"
        "    global _VAR_STORE\n"
        "    if '/compare/' in request.full_url:\n"
        "        key = 'GET /compare/' + request.full_url.split('/compare/', 1)[1]\n"
        "        entry = _pop_entry(key)\n"
        "        code, payload = entry if entry else (404, {})\n"
        "        if code >= 400:\n"
        "            raise _http_err(request.full_url, code)\n"
        "        return _Resp(code, payload)\n"
        "    tail = request.full_url.split('/variables')[-1]\n"
        "    key = request.get_method() + ' ' + (tail if tail else '/variables')\n"
        "    entry = _pop_entry(key)\n"
        "    get_key = 'GET /DEEP_LAYER_MERGE_FREEZE'\n"
        "    if entry is None and key == get_key and _VAR_STORE is not None:\n"
        "        return _Resp(200, {'value': _VAR_STORE})\n"
        "    code, payload = entry if entry else (404, {})\n"
        "    if code >= 400:\n"
        "        raise _http_err(request.full_url, code)\n"
        "    if request.get_method() in ('POST', 'PATCH') and request.data:\n"
        "        _VAR_STORE = _json.loads(request.data.decode()).get('value')\n"
        "        cur = _STATES.get(get_key)\n"
        "        is_seq = isinstance(cur, list) and cur and isinstance(cur[0], list)\n"
        "        if get_key in _STATES and not is_seq:\n"
        "            _STATES[get_key] = [200, {'value': _VAR_STORE}]\n"
        "    return _Resp(code, payload)\n"
        "urllib.request.urlopen = _fake_urlopen\n"
    )
    resolved_needs = {
        "repository-policy": {"result": "success"},
        **needs,
    }
    inferred_selected = (
        selected_deep
        if selected_deep is not None
        else sorted(
            k
            for k, v in resolved_needs.items()
            if k in DEEP_JOBS and v.get("result") != "skipped"
        )
    )
    resolved_all_deep = sorted(DEEP_JOBS) if all_deep is None else all_deep
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "freeze_manager.py"
        path.write_text(stub + body, encoding="utf-8")
        completed = subprocess.run(  # noqa: S603 - 仓库内提取的 freeze 脚本
            [sys.executable, str(path)],
            env={
                **os.environ,
                "GH_TOKEN": "stub",
                "GITHUB_REPOSITORY": "o/r",
                "GITHUB_SERVER_URL": "https://example.invalid",
                "GITHUB_RUN_ID": run_id,
                "GITHUB_SHA": sha,
                "STUB_STATES": json.dumps(stub_states),
                "DEEP_RESULT": deep_result,
                "DEEP_JOBS": json.dumps(inferred_selected),
                "ALL_DEEP_JOBS": json.dumps(resolved_all_deep),
                "NEEDS_JSON": json.dumps(resolved_needs),
            },
            capture_output=True,
            text=True,
            check=False,
        )
    return completed.returncode, completed.stdout + completed.stderr


def test_merge_freeze_state_machine() -> None:
    """红设冻结、窄绿不清、覆盖才解冻、删除失败须 loud（#538 消红非 outranked）."""
    frozen = {
        "value": (
            "deep layer red on main; lanes=container-smoke; "
            "run=https://example.invalid/o/r/actions/runs/5; sha=ssssssss"
        )
    }
    with pytest.MonkeyPatch().context() as patches:
        patches.delenv("GH_TOKEN", raising=False)
        code, output = _run_freeze_manager(
            patches,
            {
                "platform-smoke": {"result": "success"},
                "container-smoke": {"result": "failure"},
                "system-e2e": {"result": "skipped"},
                "security-full": {"result": "skipped"},
            },
            "failure",
            {"POST /variables": [201, {}]},
        )
        assert code == 0
        assert "created" in output
        # Skipped lanes must never be polluted into frozen lanes=.
        assert "lanes=container-smoke;" in output
        assert "system-e2e" not in output
        assert "security-full" not in output

        # Monotonic union: a later failing run that skips an already-frozen lane
        # must preserve that lane in PATCH rather than erasing it.
        code, output = _run_freeze_manager(
            patches,
            {
                "platform-smoke": {"result": "success"},
                "backend-capacity": {"result": "failure"},
                "container-smoke": {"result": "skipped"},
            },
            "failure",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, frozen],
                "PATCH /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
        )
        assert code == 0
        assert "updated" in output
        assert "lanes=backend-capacity,container-smoke;" in output

        # When deep-web-build fails, GitHub marks downstream selected lanes
        # skipped; freeze-manager must still record those owed lanes in lanes=.
        code, output = _run_freeze_manager(
            patches,
            {
                "deep-web-build": {"result": "failure"},
                "platform-smoke": {"result": "success"},
                "system-e2e": {"result": "skipped"},
                "container-smoke": {"result": "skipped"},
            },
            "failure",
            {"POST /variables": [201, {}]},
            selected_deep=["container-smoke", "platform-smoke", "system-e2e"],
        )
        assert code == 0
        assert "lanes=container-smoke,deep-web-build,system-e2e;" in output

        # If every lane was skipped (e.g. repository-policy failed), fail closed
        # to lanes=repository-policy, and only unfreeze once all deep lanes pass.
        code, output = _run_freeze_manager(
            patches,
            {
                "repository-policy": {"result": "failure"},
                "platform-smoke": {"result": "skipped"},
                "container-smoke": {"result": "skipped"},
            },
            "failure",
            {"POST /variables": [201, {}]},
            selected_deep=[],
        )
        assert code == 0
        assert "lanes=repository-policy;" in output

        policy_frozen = {
            "value": (
                "deep layer red on main; lanes=repository-policy; "
                "run=https://example.invalid/o/r/actions/runs/5; sha=ssssssss"
            )
        }
        code, output = _run_freeze_manager(
            patches,
            {
                "repository-policy": {"result": "success"},
                "platform-smoke": {"result": "success"},
                "container-smoke": {"result": "skipped"},
            },
            "success",
            {"GET /DEEP_LAYER_MERGE_FREEZE": [200, policy_frozen]},
        )
        assert code == 0
        assert "kept" in output

        code, output = _run_freeze_manager(
            patches,
            {
                "repository-policy": {"result": "success"},
                "platform-smoke": {"result": "success"},
                "container-smoke": {"result": "success"},
                "system-e2e": {"result": "success"},
                "backend-capacity": {"result": "success"},
                "security-full": {"result": "success"},
            },
            "success",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, policy_frozen],
                "DELETE /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
        )
        assert code == 0
        assert "cleared" in output

        # 普通证据链 push 只跑 platform-smoke：不得清掉 container-smoke 冻结。
        code, output = _run_freeze_manager(
            patches,
            {
                "platform-smoke": {"result": "success"},
                "container-smoke": {"result": "skipped"},
            },
            "success",
            {"GET /DEEP_LAYER_MERGE_FREEZE": [200, frozen]},
        )
        assert code == 0
        assert "kept" in output

        code, output = _run_freeze_manager(
            patches,
            {
                "platform-smoke": {"result": "success"},
                "container-smoke": {"result": "success"},
            },
            "success",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, frozen],
                "DELETE /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
        )
        assert code == 0
        assert "cleared" in output

        # 删除非 404 失败必须让 job 失败，不允许静默宣称已解冻。
        code, output = _run_freeze_manager(
            patches,
            {"container-smoke": {"result": "success"}},
            "success",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, frozen],
                "DELETE /DEEP_LAYER_MERGE_FREEZE": [500, {}],
            },
        )
        assert code == 1
        assert "delete failed" in output

        code, output = _run_freeze_manager(
            patches,
            {"container-smoke": {"result": "success"}},
            "success",
            {},
        )
        assert code == 0
        assert "nothing to do" in output

        # 写冻结不可达时 loud 失败，不能静默漏设。
        code, output = _run_freeze_manager(
            patches,
            {"container-smoke": {"result": "failure"}},
            "failure",
            {},
        )
        assert code == 1
        assert "retries" in output


def test_merge_freeze_fails_closed_on_403() -> None:
    """403=token 无变量能力：DITTO_AGENT_PAT 已就位，读写与读回均须 fail-closed."""
    existing = {
        "value": (
            "deep layer red on main; lanes=container-smoke; "
            "run=https://example.invalid/o/r/actions/runs/9; sha=aaaaaaaa"
        )
    }
    with pytest.MonkeyPatch().context() as patches:
        patches.delenv("GH_TOKEN", raising=False)
        for result, stubs in (
            ("success", {"GET /DEEP_LAYER_MERGE_FREEZE": [403, {}]}),
            ("failure", {"GET /DEEP_LAYER_MERGE_FREEZE": [403, {}]}),
            ("failure", {"POST /variables": [403, {}]}),
            (
                "failure",
                {
                    "GET /DEEP_LAYER_MERGE_FREEZE": [200, existing],
                    "PATCH /DEEP_LAYER_MERGE_FREEZE": [403, {}],
                },
            ),
            (
                "failure",
                {
                    "GET /DEEP_LAYER_MERGE_FREEZE": [[404, {}], [403, {}]],
                    "POST /variables": [201, {}],
                },
            ),
        ):
            code, output = _run_freeze_manager(
                patches,
                {"container-smoke": {"result": result}},
                result,
                stubs,
            )
            assert code == 1
            assert "403, fail-closed" in output


def test_merge_freeze_concurrent_ordering_readback_and_malformed_guards() -> None:
    """Concurrent main runs must not out-of-order clear or clobber freezes."""
    newer_frozen = {
        "value": (
            "deep layer red on main; lanes=backend-capacity; "
            "run=https://example.invalid/o/r/actions/runs/20; sha=mmmm2222"
        )
    }
    with pytest.MonkeyPatch().context() as patches:
        patches.delenv("GH_TOKEN", raising=False)
        # 1. Older green run (run_id=15 < 20) cannot DELETE newer freeze even if green.
        code, output = _run_freeze_manager(
            patches,
            {"backend-capacity": {"result": "success"}},
            "success",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, newer_frozen],
                "DELETE /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
            run_id="15",
            sha="mmmm1111",
        )
        assert code == 0
        assert "kept" in output
        assert "older" in output or "cannot clear" in output

        # 2. Even with run_id=21 > 20, a behind commit (compare=behind) cannot DELETE.
        code, output = _run_freeze_manager(
            patches,
            {"backend-capacity": {"result": "success"}},
            "success",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, newer_frozen],
                "GET /compare/mmmm2222...mmmm1111": [200, {"status": "behind"}],
                "DELETE /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
            run_id="21",
            sha="mmmm1111",
        )
        assert code == 0
        assert "kept" in output
        assert "not ahead" in output

        # 3. Newer commit ahead of frozen sha clears when lanes pass green.
        code, output = _run_freeze_manager(
            patches,
            {"backend-capacity": {"result": "success"}},
            "success",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, newer_frozen],
                "GET /compare/mmmm2222...mmmm3333": [200, {"status": "ahead"}],
                "DELETE /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
            run_id="22",
            sha="mmmm3333",
        )
        assert code == 0
        assert "cleared" in output

        # 4. Older failing run preserves pure union AND newer watermark (run=20).
        code, output = _run_freeze_manager(
            patches,
            {
                "backend-capacity": {"result": "success"},
                "platform-smoke": {"result": "failure"},
            },
            "failure",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [200, newer_frozen],
                "PATCH /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
            run_id="15",
            sha="mmmm1111",
        )
        assert code == 0
        assert "lanes=backend-capacity,platform-smoke;" in output
        assert "/runs/20;" in output
        assert "sha=mmmm2222" in output

        # 5. Concurrent PATCH clobber detected by read-back retries and preserves union.
        clobbered = {
            "value": (
                "deep layer red on main; lanes=container-smoke,system-e2e; "
                "run=https://example.invalid/o/r/actions/runs/21; sha=mmmm2222"
            )
        }
        merged = {
            "value": (
                "deep layer red on main; "
                "lanes=backend-capacity,container-smoke,system-e2e; "
                "run=https://example.invalid/o/r/actions/runs/21; sha=mmmm2222"
            )
        }
        code, output = _run_freeze_manager(
            patches,
            {"backend-capacity": {"result": "failure"}},
            "failure",
            {
                "GET /DEEP_LAYER_MERGE_FREEZE": [
                    [200, newer_frozen],  # attempt 1 initial GET
                    [200, clobbered],  # attempt 1 read-back (clobbered!)
                    [200, clobbered],  # attempt 2 initial GET sees concurrent writer
                    [200, merged],  # attempt 2 read-back confirms union persisted
                ],
                "PATCH /DEEP_LAYER_MERGE_FREEZE": [204, {}],
            },
            run_id="22",
            sha="mmmm3333",
        )
        assert code == 0
        assert "clobbered" in output
        assert "lanes=backend-capacity,container-smoke,system-e2e;" in output

        # 6. Manual/malformed freeze without lanes= is kept rather than deleted.
        for bad_value in ("manual freeze", "deep layer red on main; lanes=; run=u"):
            code, output = _run_freeze_manager(
                patches,
                {"backend-capacity": {"result": "success"}},
                "success",
                {
                    "GET /DEEP_LAYER_MERGE_FREEZE": [200, {"value": bad_value}],
                    "DELETE /DEEP_LAYER_MERGE_FREEZE": [204, {}],
                },
                run_id="99",
                sha="mmmm9999",
            )
            assert code == 0
            assert "kept" in output
            assert "without lanes=" in output


def test_ci_preserves_system_failure_evidence_and_checks_diff_hygiene() -> None:
    workflow = _workflow("ci.yml")
    repository_steps = workflow["jobs"]["repository-policy"]["steps"]
    checkout = repository_steps[0]
    assert checkout["with"]["fetch-depth"] == 0
    diff_hygiene = next(
        step["run"] for step in repository_steps if step.get("name") == "Diff hygiene"
    )
    assert 'git diff --check "$base" "$GITHUB_SHA"' in diff_hygiene
    assert 'git show --check --format= "$GITHUB_SHA"' in diff_hygiene

    system_steps = _workflow("deep-ci.yml")["jobs"]["system-e2e"]["steps"]
    upload = next(
        step
        for step in system_steps
        if step.get("name") == "Upload system browser evidence"
    )
    assert upload["if"] == "${{ always() }}"
    assert upload["with"]["path"] == "build/system-e2e"
    assert "github.event_name == 'pull_request'" in str(
        upload["with"]["retention-days"]
    )
    # 深度层单次共享构建（local-179 Batch 0B）：deep-web-build 产出工件，
    # system-e2e 下载消费而不再重复执行 task web-build。
    deep_workflow = _workflow("deep-ci.yml")
    deep_web_steps = deep_workflow["jobs"]["deep-web-build"]["steps"]
    assert any(
        step.get("name") == "Build production Web"
        and step.get("run") == "task web-build"
        for step in deep_web_steps
    )
    assert any(
        "upload-artifact@" in str(step.get("uses", ""))
        and "deep-web-dist-" in str(step.get("with", {}).get("name", ""))
        for step in deep_web_steps
    )
    assert any(
        "download-artifact@" in str(step.get("uses", ""))
        and "deep-web-dist-" in str(step.get("with", {}).get("name", ""))
        and step.get("with", {}).get("path") == "apps/web/dist"
        for step in system_steps
    )
    assert not any(step.get("run") == "task web-build" for step in system_steps)

    for job_name, step_name in (
        ("backend-tests", "Upload coverage evidence"),
        ("web-build", "Upload Web build"),
    ):
        step = next(
            item
            for item in workflow["jobs"][job_name]["steps"]
            if item.get("name") == step_name
        )
        assert "github.event_name == 'pull_request'" in str(
            step["with"]["retention-days"]
        )


def test_backend_coverage_merges_shards_and_enforces_the_floor() -> None:
    """Backend coverage must prove shard completeness and a 90% floor."""
    workflow = _workflow("ci.yml")
    backend = workflow["jobs"]["backend-tests"]
    checkout = backend["steps"][0]
    assert checkout["with"]["fetch-depth"] == 0

    coverage_step = next(
        step
        for step in backend["steps"]
        if "backend-coverage-combine" in step.get("run", "")
    )
    assert "--count 6" in coverage_step["run"]
    assert "--skip-capacity" in coverage_step["run"]
    shards_job = workflow["jobs"]["backend-shards"]
    assert shards_job["strategy"]["matrix"]["index"] == [0, 1, 2, 3, 4, 5]
    assert shards_job["strategy"]["max-parallel"] == 6
    assert any("--count 6" in str(step.get("run", "")) for step in shards_job["steps"])
    assert "tooling.quality.coverage_gate" in coverage_step["run"]
    assert "--backend-json coverage.json" in coverage_step["run"]
    assert (
        "--branch-baseline tooling/quality/coverage_baseline.json"
        in coverage_step["run"]
    )
    assert "HEAD^2" in coverage_step["run"]
    assert "HEAD^1" in coverage_step["run"]
    assert '--base "$patch_base"' in coverage_step["run"]
    # 黄金快照基线与 slow_test_gate 复用 marker-dump 均在 backend-tests 生效。
    assert any(
        step.get("run") == "task test -- --snapshot" for step in backend["steps"]
    )
    slow_report = next(
        step
        for step in backend["steps"]
        if step.get("name") == "New test duration report"
    )
    assert "--markers build/marker-dump/markers.json" in slow_report["run"]
    # architecture-harness 回归浅克隆，不再全史拉取。
    arch_checkout = workflow["jobs"]["architecture-harness"]["steps"][0]
    assert arch_checkout.get("with", {}).get("fetch-depth") != 0
    # web-quality 在 PR 上以纯 stdlib coverage_gate + HEAD^1 强制前端 Patch 覆盖率门。
    web_steps = workflow["jobs"]["web-quality"]["steps"]
    web_patch = next(
        step
        for step in web_steps
        if "tooling.quality.coverage_gate" in step.get("run", "")
    )
    assert "--web-json apps/web/coverage/coverage-final.json" in web_patch["run"]
    assert "python3 -m tooling.quality.coverage_gate" in web_patch["run"]
    assert "HEAD^2" in web_patch["run"]
    assert "HEAD^1" in web_patch["run"]
    assert '--base "$patch_base"' in web_patch["run"]
    assert "--unshallow" not in web_patch["run"]
    assert "continue-on-error" not in web_patch
    # 分片证据参与合并（#225）；capacity 慢车道移深度层（#538），快速门
    # 合并不再消费其工件——其自身证据由深度层 job 保全。
    artifact_downloads = json.dumps(backend["steps"])
    assert "backend-shard-" in artifact_downloads
    assert "marker-dump-" in artifact_downloads
    assert "backend-capacity-" not in artifact_downloads
    deep_capacity = _workflow("deep-ci.yml")["jobs"]["backend-capacity"]["steps"]
    assert any(
        step.get("name") == "Preserve capacity evidence" for step in deep_capacity
    )
    # 必要产物缺失在下载后点名失败（#342）：download-artifact 无
    # if-no-files-found 输入（属 upload-artifact），用显式存在性校验步。
    verify = next(
        step
        for step in backend["steps"]
        if step.get("name") == "Verify required artifacts present"
    )
    assert "shard-*.json" in verify["run"]
    assert "-ne 6" in verify["run"]
    assert "markers.json" in verify["run"]
    for step in backend["steps"]:
        if "download-artifact" in str(step.get("uses", "")):
            assert "if-no-files-found" not in step.get("with", {})


def test_ci_has_explicit_pit_and_supported_platform_gates() -> None:
    """PIT correctness stays an explicit CI gate (#350): shards execute the
    pit-marked suite and the backend-tests job proves it from artifacts."""
    workflow = _workflow("ci.yml")
    jobs = workflow["jobs"]
    backend_steps = json.dumps(jobs["backend-tests"])
    assert "required_suite_evidence" in backend_steps
    assert "--pit-marker" in backend_steps
    assert "--markers" in backend_steps
    assert "test_openapi_conformance.py" in backend_steps
    assert "test_validation_error_compatibility.py" in backend_steps
    # PIT 红线证据的无过滤收集在并行 marker-dump job（#538 串行 PIT 并行化）。
    marker_job = jobs["marker-dump"]
    assert "--dump-to" in json.dumps(marker_job["steps"])
    assert marker_job["needs"] == "repository-policy"
    assert "marker-dump" in jobs["backend-tests"]["needs"]

    platform = _workflow("deep-ci.yml")["jobs"]["platform-smoke"]
    assert platform["runs-on"] == "macos-15"
    platform_steps = json.dumps(platform)
    assert "./.github/actions/setup-toolchain" in platform_steps
    assert "task check-backend" in platform_steps
    assert "task check-web" in platform_steps


def test_platform_smoke_is_macos_only_and_runs_behavior_not_only_types() -> None:
    """平台冒烟只剩 macOS（Windows 一路 2026-12 拿掉），且必须执行行为，
    不只是让双栈通过类型检查。"""
    platform = _workflow("deep-ci.yml")["jobs"]["platform-smoke"]
    assert platform["runs-on"] == "macos-15"
    # 不留只在被拿掉的那一路上才成立的步骤、条件或单项矩阵。
    assert "windows" not in json.dumps(platform).lower()
    assert "matrix" not in json.dumps(platform)

    steps = {step.get("name"): step for step in platform["steps"]}
    assert steps["macOS backend core unit"]["run"] == "task platform-backend-unit"
    assert steps["macOS loopback API smoke"]["run"] == "task platform-api-smoke"

    workspace = yaml.safe_load((ROOT / "Taskfile.yml").read_text(encoding="utf-8"))
    tasks = workspace["tasks"]
    backend = _command(tasks["platform-backend-unit"])
    assert "packages/kernel/tests/unit/test_identity.py" in backend
    assert "apps/backend/tests/unit/test_main_unit.py" in backend
    assert "test_artifact_file_primitives_unit.py" in backend
    assert "test_artifact_service_unit.py" in backend
    assert "--no-cov" in backend

    assert "python -m tooling.dev.platform_smoke" in _command(
        tasks["platform-api-smoke"]
    )


def test_contract_job_uses_the_complete_root_contract_gate() -> None:
    """Hosted CI keeps static + cohort gates here; conformance EXECUTES in
    shards and is proven fail-closed in backend-tests (#350), never dropped."""
    workflow = _workflow("ci.yml")
    steps = workflow["jobs"]["api-contract"]["steps"]
    contract_step = next(step for step in steps if step.get("name") == "Contract gate")
    run = contract_step["run"]
    assert "task contract-static" in run
    assert "task cohort-compatibility-check" in run
    assert "task contract-conformance" not in run  # 由分片执行+证据核验承载
    assert any(step.get("run") == "task contract-toolchain-bootstrap" for step in steps)
    backend_steps = json.dumps(workflow["jobs"]["backend-tests"]["steps"])
    assert "required_suite_evidence" in backend_steps
    # Web-only PR（无 backend-shards）必须仍直跑 conformance（#350 P1）。
    fallback = next(
        step
        for step in steps
        if step.get("name") == "Contract conformance (no shard evidence this run)"
    )
    assert fallback["run"] == "task contract-conformance"
    assert "backend-shards" in fallback["if"]
    assert "!" in fallback["if"]


def test_required_ci_executes_all_release_policy_tests() -> None:
    workflow = _workflow("ci.yml")
    jobs = workflow["jobs"]
    assert "release-policy" not in jobs
    harness_steps = jobs["architecture-harness"]["steps"]
    assert any(step.get("run") == "task harness-check" for step in harness_steps)

    workspace = yaml.safe_load((ROOT / "Taskfile.yml").read_text(encoding="utf-8"))
    tasks = workspace["tasks"]
    assert "tooling-test" in _dependencies(tasks["harness-check"])
    tooling_cmd = _command(tasks["tooling-test"])
    assert "tooling/release/tests" in tooling_cmd
    assert "test_cohort_manifest.py" not in tooling_cmd

    # backend-quality is folded into backend-types so lint/fmt/types share one runner.
    assert "backend-quality" not in jobs
    type_commands = {step.get("run") for step in jobs["backend-types"]["steps"]}
    assert {
        "task fmt-check",
        "task lint",
        "task type -- --all --clean",
    } <= type_commands


def test_every_remote_action_is_pinned_to_a_full_commit_sha() -> None:
    violations: list[str] = []
    action_files = sorted(WORKFLOWS.glob("*.yml")) + sorted(
        LOCAL_ACTIONS.glob("*/action.yml")
    )
    for workflow_path in action_files:
        for line_number, line in enumerate(workflow_path.read_text().splitlines(), 1):
            stripped = line.strip()
            if not stripped.startswith("uses:") and not stripped.startswith("- uses:"):
                continue
            reference = stripped.split("uses:", maxsplit=1)[1].strip().split()[0]
            if not reference.startswith("./") and not PINNED_ACTION.fullmatch(
                reference
            ):
                violations.append(f"{workflow_path.name}:{line_number}:{reference}")
    assert violations == []


def test_bun_setup_reads_the_root_package_manager_contract() -> None:
    action = LOCAL_ACTIONS / "setup-bun" / "action.yml"
    assert action.is_file()
    content = action.read_text(encoding="utf-8")
    assert "package.json" in content
    assert "packageManager" in content
    assert "oven-sh/setup-bun@" in content

    for workflow_path in sorted(WORKFLOWS.glob("*.yml")):
        content = workflow_path.read_text(encoding="utf-8")
        assert "BUN_VERSION:" not in content
        assert "bun-version:" not in content
        assert "oven-sh/setup-bun@" not in content
        if "bun install" in content or "bun run" in content:
            assert "uses: ./.github/actions/setup-bun" in content


def test_bun_workspace_uses_one_isolated_registry_contract() -> None:
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert package["private"] is True
    assert package["packageManager"] == "bun@1.3.14"
    assert package["workspaces"] == ["apps/web"]
    assert package["trustedDependencies"] == []

    bunfig = tomllib.loads((ROOT / "bunfig.toml").read_text(encoding="utf-8"))
    install = bunfig["install"]
    assert install["linker"] == "isolated"
    assert install["registry"] == "https://registry.npmjs.org"
    assert install["hoistPattern"] == []
    assert install["publicHoistPattern"] == []
    assert bunfig["install"]["lockfile"]["save"] is True

    assert (ROOT / "bun.lock").is_file()
    forbidden = (
        "bun.lockb",
        "package-lock.json",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "yarn.lock",
    )
    assert [name for name in forbidden if (ROOT / name).exists()] == []


def test_workflows_have_read_only_defaults_and_no_top_level_path_filters() -> None:
    for workflow_path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = _workflow(workflow_path.name)
        assert workflow.get("permissions") == {"contents": "read"}
        for trigger in workflow.get("on", {}).values():
            if isinstance(trigger, dict):
                assert "paths" not in trigger
                assert "paths-ignore" not in trigger


def test_security_workflow_covers_both_stacks_and_required_scanners() -> None:
    workflow = _workflow("security.yml")
    matrix = workflow["jobs"]["codeql"]["strategy"]["matrix"]["language"]
    assert set(matrix) == {"python", "javascript-typescript", "actions"}
    content = (
        (WORKFLOWS / "security.yml").read_text()
        + (ROOT / "tooling/release/artifact_gate.py").read_text()
    ).lower()
    for required in ("gitleaks", "osv", "trivy", "spdx", "security-gate"):
        assert required in content
    assert "scan source --recursive" in content
    assert "continue-on-error" not in content
    assert "command -v" not in content
    assert "|| true" not in content
    assert "/var/run/docker.sock" not in content
    scanner_references = re.findall(
        r"(?:docker\.io|ghcr\.io)/[^\s]+@sha256:[0-9a-f]{64}", content
    )
    assert scanner_references
    assert all(
        ":" in reference.rsplit("/", maxsplit=1)[1] for reference in scanner_references
    )


_GITLEAKS_FINGERPRINT = re.compile(
    r"^(?:(?P<sha>[0-9a-f]{40}):)?(?P<path>.+):(?P<rule>[a-z0-9-]+):(?P<line>[1-9][0-9]*)$"
)


def _git_clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    git_bin = shutil.which("git")
    assert git_bin is not None
    return subprocess.run(  # noqa: S603 - fixed git invocation over local repo
        [git_bin, *args],
        cwd=repo_root,
        env=_git_clean_env(),
        capture_output=True,
        check=False,
    )


def _validate_commit_fingerprint(
    entry: str,
    sha: str,
    rel_path: str,
    line_no: int,
    *,
    repo_root: Path,
    reachable_commits: set[str],
    blob_line_counts: dict[tuple[str, str], int | None],
) -> str | None:
    if sha not in reachable_commits:
        return f"unreachable commit: {entry}"
    cache_key = (sha, rel_path)
    if cache_key not in blob_line_counts:
        show_proc = _run_git(repo_root, "show", f"{sha}:{rel_path}")
        blob_line_counts[cache_key] = (
            len(show_proc.stdout.splitlines()) if show_proc.returncode == 0 else None
        )
    blob_lines = blob_line_counts[cache_key]
    if blob_lines is None:
        return f"missing path at commit: {entry}"
    if not (1 <= line_no <= blob_lines):
        return f"line {line_no} out of range (1..{blob_lines}) at commit: {entry}"
    return None


def _validate_gitleaksignore_entries(
    fingerprints: Sequence[str], *, repo_root: Path
) -> list[str]:
    """Validate format and live reachability of `.gitleaksignore` fingerprints.

    Tree-level entries (``path:rule:line``) are always checked against the
    working tree. Commit-level entries (``sha:path:rule:line``) are checked
    against full git history whenever the checkout is non-shallow; non-zero
    ``git rev-parse`` fails closed.
    """
    violations: list[str] = []
    if len(set(fingerprints)) != len(fingerprints):
        violations.append("duplicate fingerprint entry")

    shallow_proc = _run_git(repo_root, "rev-parse", "--is-shallow-repository")
    if shallow_proc.returncode != 0:
        violations.append("git rev-parse --is-shallow-repository failed")
        return violations
    is_full_history = (
        shallow_proc.stdout.decode("utf-8", errors="replace").strip() == "false"
    )
    reachable_commits: set[str] | None = None
    if is_full_history:
        rev_proc = _run_git(repo_root, "rev-list", "--all")
        if rev_proc.returncode != 0:
            violations.append("git rev-list --all failed")
            return violations
        reachable_commits = set(
            rev_proc.stdout.decode("utf-8", errors="replace").splitlines()
        )

    blob_line_counts: dict[tuple[str, str], int | None] = {}
    for entry in fingerprints:
        match = _GITLEAKS_FINGERPRINT.fullmatch(entry)
        if match is None:
            violations.append(f"invalid fingerprint syntax: {entry}")
            continue
        sha = match.group("sha")
        rel_path = match.group("path")
        line_no = int(match.group("line"))
        if sha is None:
            target = repo_root / rel_path
            if not target.is_file():
                violations.append(f"missing tree file: {entry}")
            elif not (
                1 <= line_no <= (line_count := len(target.read_bytes().splitlines()))
            ):
                violations.append(
                    f"line {line_no} out of range (1..{line_count}) in tree: {entry}"
                )
        elif reachable_commits is not None:
            err = _validate_commit_fingerprint(
                entry,
                sha,
                rel_path,
                line_no,
                repo_root=repo_root,
                reachable_commits=reachable_commits,
                blob_line_counts=blob_line_counts,
            )
            if err is not None:
                violations.append(err)
    return violations


def test_gitleaks_false_positives_are_individually_fingerprinted() -> None:
    ignore_path = ROOT / ".gitleaksignore"
    assert ignore_path.is_file()
    fingerprints = [
        line.strip()
        for line in ignore_path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert fingerprints
    assert _validate_gitleaksignore_entries(fingerprints, repo_root=ROOT) == []

    config = (ROOT / ".gitleaks.toml").read_text()
    assert "commits =" not in config
    assert "paths =" not in config


def test_gitleaksignore_validator_rejects_stale_and_drifted_entries(
    tmp_path: Path,
) -> None:
    """机器存活门必须拦截孤儿提交、已删文件和行号越界条目."""
    assert _run_git(tmp_path, "init", "-q").returncode == 0
    assert (
        _run_git(tmp_path, "config", "user.email", "policy@example.invalid").returncode
        == 0
    )
    assert _run_git(tmp_path, "config", "user.name", "Policy Test").returncode == 0
    sample = tmp_path / "sample.txt"
    sample.write_text("line1\nline2\n", encoding="utf-8")
    assert _run_git(tmp_path, "add", "sample.txt").returncode == 0
    assert _run_git(tmp_path, "commit", "-qm", "init").returncode == 0
    rev_proc = _run_git(tmp_path, "rev-parse", "HEAD")
    assert rev_proc.returncode == 0
    live_sha = rev_proc.stdout.decode("utf-8").strip()

    assert (
        _validate_gitleaksignore_entries(
            [
                f"{live_sha}:sample.txt:generic-api-key:2",
                "sample.txt:generic-api-key:1",
            ],
            repo_root=tmp_path,
        )
        == []
    )
    violations = _validate_gitleaksignore_entries(
        [
            f"{'0' * 40}:sample.txt:generic-api-key:1",
            f"{live_sha}:deleted.txt:generic-api-key:1",
            f"{live_sha}:sample.txt:generic-api-key:99",
            "deleted.txt:generic-api-key:1",
            "sample.txt:generic-api-key:50",
        ],
        repo_root=tmp_path,
    )
    assert len(violations) == 5
    assert any("unreachable commit" in v for v in violations)
    assert any("missing path at commit" in v for v in violations)
    assert any("out of range" in v and "at commit" in v for v in violations)
    assert any("missing tree file" in v for v in violations)
    assert any("out of range" in v and "in tree" in v for v in violations)


def test_dockerignore_excludes_local_state_and_agent_metadata() -> None:
    """容器构建上下文必须排除本地账本 state/ 与代理配置 .zcode/."""
    lines = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "state/" in lines
    assert ".zcode/" in lines


def test_ci_gate_calls_and_requires_the_complete_security_workflow() -> None:
    ci_workflow = _workflow("ci.yml")
    security_job = ci_workflow["jobs"]["security-quick"]
    assert security_job["uses"] == "./.github/workflows/security.yml"
    assert security_job["with"] == {"full-analysis": False}
    assert security_job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "security-events": "write",
    }
    assert "security-quick" in ci_workflow["jobs"]["ci-gate"]["needs"]

    deep_workflow = _workflow("deep-ci.yml")
    security_full = deep_workflow["jobs"]["security-full"]
    assert security_full["uses"] == "./.github/workflows/security.yml"
    assert security_full["with"]["full-analysis"] is True
    assert "security-full" in deep_workflow["jobs"]["deep-gate"]["needs"]

    security_workflow = _workflow("security.yml")
    assert "workflow_call" in security_workflow["on"]
    assert "skip-quick" in security_workflow["on"]["workflow_call"]["inputs"]


def test_gitleaks_scan_is_single_version_and_digest_pinned() -> None:
    content = (WORKFLOWS / "security.yml").read_text()
    gitleaks_refs = [
        line.strip() for line in content.splitlines() if "gitleaks:v" in line
    ]
    assert len(gitleaks_refs) == 1
    assert "@sha256:" in gitleaks_refs[0]
    assert "v8.18.4" not in content

    workflow = _workflow("security.yml")
    gitleaks_steps = workflow["jobs"]["gitleaks"]["steps"]
    checkout_depth = str(gitleaks_steps[0]["with"]["fetch-depth"])
    assert "pull_request" in checkout_depth
    assert "!inputs.full-analysis" in checkout_depth
    scan_run = gitleaks_steps[1]["run"]
    assert "${BASE_SHA}..${HEAD_SHA}" in scan_run
    assert "--all" in scan_run
    assert "--max-parents=0" in scan_run
    assert len(gitleaks_steps) >= 3
    liveness_step = gitleaks_steps[2]
    assert ".gitleaksignore" in liveness_step["run"]
    assert "rev-list" in liveness_step["run"]


def _git_out(cwd: Path, *args: str) -> str:
    proc = _run_git(cwd, *args)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _run_gitleaks_prep(
    clone: Path,
    origin: Path,
    ref_num: str,
    prep_script: str,
    *,
    base_sha: str,
    head_sha: str,
    pr_commits: str,
) -> subprocess.CompletedProcess[str]:
    bash_bin = shutil.which("bash")
    assert bash_bin is not None
    clone.mkdir()
    _git_out(clone, "init")
    _git_out(clone, "remote", "add", "origin", str(origin))
    _git_out(
        clone,
        "fetch",
        "--no-tags",
        "--depth=2",
        "origin",
        f"+refs/pull/{ref_num}/merge:refs/remotes/pull/{ref_num}/merge",
    )
    _git_out(clone, "checkout", "--force", f"refs/remotes/pull/{ref_num}/merge")
    return subprocess.run(  # noqa: S603 - executes checked-in security.yml guard
        [bash_bin, "-euo", "pipefail", "-c", prep_script],
        cwd=clone,
        env={
            **os.environ,
            "EVENT_NAME": "pull_request",
            "FULL_ANALYSIS": "false",
            "BASE_SHA": base_sha,
            "HEAD_SHA": head_sha,
            "PR_NUMBER": ref_num,
            "PR_COMMITS": pr_commits,
            "GH_TOKEN": "stub",
        },
        capture_output=True,
        text=True,
        check=False,
    )


def _commit_file(repo: Path, filename: str, content: str, msg: str) -> str:
    (repo / filename).write_text(content, encoding="utf-8")
    _git_out(repo, "add", ".")
    _git_out(repo, "commit", "-m", msg)
    return _git_out(repo, "rev-parse", "HEAD")


def test_gitleaks_incremental_guard_handles_merge_and_force_push() -> None:
    """PR gitleaks fetch guard must reject shallow roots and survive force-pushes."""
    scan_run = _workflow("security.yml")["jobs"]["gitleaks"]["steps"][1]["run"]
    prep_script = (
        scan_run.split("docker run --rm", 1)[0] + '\necho "LOG_OPTS=$log_opts"\n'
    )
    with tempfile.TemporaryDirectory() as temporary:
        tmp = Path(temporary)
        origin = tmp / "origin"
        origin.mkdir()
        _git_out(origin, "init", "-b", "main")
        _git_out(origin, "config", "user.name", "Test")
        _git_out(origin, "config", "user.email", "test@example.invalid")
        _git_out(origin, "config", "uploadpack.allowReachableSHA1InWant", "true")
        _commit_file(origin, "m0.txt", "m0\n", "m0")
        _git_out(origin, "checkout", "-b", "pr")
        c1 = _commit_file(origin, "c1.txt", "c1\n", "c1")

        _git_out(origin, "checkout", "main")
        m25 = ""
        for idx in range(1, 26):
            m25 = _commit_file(origin, f"m{idx}.txt", f"m{idx}\n", f"m{idx}")

        _git_out(origin, "checkout", "pr")
        _git_out(origin, "merge", "--no-ff", "main", "-m", "c2 merge main")
        c2 = _git_out(origin, "rev-parse", "HEAD")
        _git_out(origin, "update-ref", "refs/pull/42/head", c2)
        _git_out(origin, "checkout", "-b", "pr-merge", m25)
        _git_out(origin, "merge", "--no-ff", "pr", "-m", "synthetic merge")
        _git_out(
            origin,
            "update-ref",
            "refs/pull/42/merge",
            _git_out(origin, "rev-parse", "HEAD"),
        )

        clone1 = tmp / "clone1"
        res1 = _run_gitleaks_prep(
            clone1, origin, "42", prep_script, base_sha=m25, head_sha=c2, pr_commits="2"
        )
        assert res1.returncode == 0, res1.stderr
        assert f"LOG_OPTS={m25}..{c2}" in res1.stdout
        assert set(_git_out(clone1, "rev-list", f"{m25}..{c2}").splitlines()) == {
            c1,
            c2,
        }
        assert _git_out(clone1, "rev-list", "--max-parents=0", f"{m25}..{c2}") == ""

        # Force-push moves refs/pull/43/head after depth-2 checkout of Merge(m25, a1).
        _git_out(origin, "checkout", "-b", "pr-force", m25)
        a1 = _commit_file(origin, "a1.txt", "a1\n", "a1")
        _git_out(origin, "checkout", "-b", "pr-force-merge", m25)
        _git_out(origin, "merge", "--no-ff", "pr-force", "-m", "synthetic merge a1")
        _git_out(
            origin,
            "update-ref",
            "refs/pull/43/merge",
            _git_out(origin, "rev-parse", "HEAD"),
        )
        _git_out(origin, "checkout", "-b", "pr-force-v2", m25)
        a2 = _commit_file(origin, "a2.txt", "a2\n", "a2 force pushed")
        _git_out(origin, "update-ref", "refs/pull/43/head", a2)

        clone2 = tmp / "clone2"
        res2 = _run_gitleaks_prep(
            clone2, origin, "43", prep_script, base_sha=m25, head_sha=a1, pr_commits="1"
        )
        assert res2.returncode == 0, res2.stderr
        assert set(_git_out(clone2, "rev-list", f"{m25}..{a1}").splitlines()) == {a1}


def test_setup_toolchain_and_macos_libomp_cache_isolate_runtimes() -> None:
    action = yaml.safe_load(
        (LOCAL_ACTIONS / "setup-toolchain" / "action.yml").read_text(encoding="utf-8")
    )
    steps = action["runs"]["steps"]
    bun_step = next(s for s in steps if s.get("uses") == "./.github/actions/setup-bun")
    uv_step = next(
        s for s in steps if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")
    )
    assert bun_step["if"] == "${{ inputs.workspace != 'python' }}"
    assert uv_step["if"] == "${{ inputs.workspace != 'web' }}"
    all_runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "uv venv" not in all_runs
    assert "python3 tooling/dev/toolchain.py --workspace web" in all_runs
    assert 'task toolchain-check -- --workspace "${{ inputs.workspace }}"' in all_runs

    platform_steps = _workflow("deep-ci.yml")["jobs"]["platform-smoke"]["steps"]
    libomp_cache = next(
        s
        for s in platform_steps
        if "actions/cache@" in str(s.get("uses", ""))
        and "libomp" in str(s.get("with", {}).get("path", ""))
    )
    assert "/opt/homebrew/Cellar/libomp" in libomp_cache["with"]["path"]
    assert "/opt/homebrew/opt/libomp" in libomp_cache["with"]["path"]
    assert "macos-15" in libomp_cache["with"]["key"]
    libomp_install = next(
        s
        for s in platform_steps
        if s.get("name") == "Install libomp for native wheels (macOS)"
    )
    assert libomp_install["env"]["HOMEBREW_NO_AUTO_UPDATE"] == "1"
    assert libomp_install["env"]["HOMEBREW_NO_INSTALL_CLEANUP"] == "1"


def test_release_workflow_attests_every_release_artifact() -> None:
    workflow = _workflow("release.yml")
    build = workflow["jobs"]["build"]
    publish = workflow["jobs"]["publish"]
    assert build["permissions"] == {
        "actions": "read",
        "contents": "read",
    }
    assert publish["needs"] == "build"
    assert publish["permissions"] == {
        "actions": "read",
        "attestations": "write",
        "contents": "write",
        "id-token": "write",
    }
    assert not any(
        str(step.get("uses", "")).startswith("actions/checkout@")
        for step in publish["steps"]
    )
    publish_scripts = "\n".join(str(step.get("run", "")) for step in publish["steps"])
    for forbidden in ("bun ", "docker ", "pixi ", "python "):
        assert forbidden not in publish_scripts
    staging = next(
        step
        for step in build["steps"]
        if step.get("name") == "Upload verified release staging"
    )
    assert staging["with"]["retention-days"] == 1
    verify_step = next(
        step
        for step in publish["steps"]
        if step.get("name") == "Export and verify attestation bundle"
    )
    verify_script = verify_step["run"]
    assert 'gh attestation verify "$subject"' in verify_script
    for required_subject in (
        "dist/ditto-image.tar",
        "dist/ditto-backend.spdx.json",
        "dist/ditto-web.tar",
        "dist/ditto-web.spdx.json",
        "dist/SHA256SUMS",
    ):
        assert required_subject in verify_script
    for required_flag in (
        "--repo",
        "--bundle dist/ditto-release.attestation.json",
        "--signer-workflow",
        "--source-digest",
        "--source-ref",
        "--deny-self-hosted-runners",
    ):
        assert required_flag in verify_script
    content = (WORKFLOWS / "release.yml").read_text()
    for required in (
        "actions/attest-build-provenance@",
        "dist/ditto-image.tar",
        "dist/ditto-backend.spdx.json",
        "dist/ditto-web.tar",
        "dist/ditto-web.spdx.json",
        "dist/SHA256SUMS",
        "dist/ditto-release.attestation.json",
        "gh release create",
        "github.event_name == 'push'",
    ):
        assert required in content
    for retired in (
        "scan-backend-sources",
        "ditto-backend-source-provenance",
        "release-cohort.json",
        "ditto-release-cohort.tar",
        "register-previous",
        "next-cohort-policy",
    ):
        assert retired not in content


def test_contract_gate_validates_the_checked_in_policy() -> None:
    workspace = yaml.safe_load((ROOT / "Taskfile.yml").read_text(encoding="utf-8"))
    tasks = workspace["tasks"]
    assert "python -m tooling.release.compatibility_policy" in _command(
        tasks["cohort-compatibility-check"]
    )
    assert "cohort-compatibility-check" in _dependencies(tasks["check-contract"])


def test_release_requires_main_ci_and_verifies_the_exact_runtime_subject() -> None:
    """A tag must pass main CI + Deep CI + unfreeze and delegate to artifact_gate."""
    workflow = _workflow("release.yml")
    steps = workflow["jobs"]["build"]["steps"]
    provenance = next(
        step["run"]
        for step in steps
        if step.get("name") == "Verify release source provenance"
    )
    for required in (
        "git merge-base --is-ancestor",
        "origin/main",
        "actions/workflows/${workflow_file}/runs",
        'latest_main_conclusion "ci.yml" \'["push"]\'',
        'latest_main_conclusion "deep-ci.yml" '
        + '\'["push","workflow_dispatch","schedule"]\'',
        "head_sha=$GITHUB_SHA",
        '.head_branch == "main"',
        "sort_by([(.run_started_at // .created_at), .id])",
        'latest_conclusion" = "success"',
        'latest_deep_conclusion" = "success"',
        "actions/variables/DEEP_LAYER_MERGE_FREEZE",
        '"404"',
        "exit 1",
    ):
        assert required in provenance
    assert "status=success" not in provenance

    # Execute the checked-in jq filter on an equal-second tie to verify the
    # newer queued/failed run (id=200) is never shadowed by an older success (id=100).
    jq_bin = shutil.which("jq")
    assert jq_bin is not None
    jq_filter = provenance.split("jq --raw-output", 1)[1].split("'", 2)[1]
    tie_payload = json.dumps(
        {
            "workflow_runs": [
                {
                    "id": 200,
                    "head_sha": "a" * 40,
                    "head_branch": "main",
                    "event": "workflow_dispatch",
                    "created_at": "2026-12-11T01:00:05Z",
                    "run_started_at": None,
                    "conclusion": None,
                },
                {
                    "id": 100,
                    "head_sha": "a" * 40,
                    "head_branch": "main",
                    "event": "push",
                    "created_at": "2026-12-11T01:00:05Z",
                    "run_started_at": "2026-12-11T01:00:05Z",
                    "conclusion": "success",
                },
            ]
        }
    )
    tie_result = subprocess.run(  # noqa: S603 - executes checked-in jq filter
        [
            jq_bin,
            "--raw-output",
            "--arg",
            "sha",
            "a" * 40,
            "--argjson",
            "events",
            '["push","workflow_dispatch","schedule"]',
            jq_filter,
        ],
        input=tie_payload,
        capture_output=True,
        text=True,
        check=True,
    )
    assert tie_result.stdout.strip() == ""

    toolchain_step = next(
        step
        for step in steps
        if step.get("uses") == "./.github/actions/setup-toolchain"
    )
    assert toolchain_step.get("with", {}).get("workspace") == "both"
    assert any(
        str(step.get("uses", "")).startswith("docker/setup-buildx-action@")
        for step in steps
    )

    web_index, web_step = next(
        (idx, step)
        for idx, step in enumerate(steps)
        if step.get("name") == "Build immutable Web release artifact"
    )
    expose_index = next(
        idx
        for idx, step in enumerate(steps)
        if step.get("uses") == "./.github/actions/expose-gha-cache"
    )
    gate_index, gate_step = next(
        (idx, step)
        for idx, step in enumerate(steps)
        if "tooling.release.artifact_gate" in str(step.get("run", ""))
    )
    # Expose GHA cache token only after web-build, immediately before artifact_gate.
    assert web_index < expose_index < gate_index
    assert web_step["run"] == "task web-build"
    assert web_step["env"]["DITTO_PRODUCT_VERSION"] == (
        "${{ steps.identity.outputs.product_version }}"
    )
    assert web_step["env"]["DITTO_GIT_SHA"] == "${{ github.sha }}"

    gate_run = gate_step["run"]
    for required in (
        "uv run --no-sync python -m tooling.release.artifact_gate",
        '--expected-version "${{ steps.identity.outputs.product_version }}"',
        '--image-tag "ditto-release:${{ github.sha }}"',
        "--buildx-cache-scope ditto-release",
        "--prune-scanner-reports",
    ):
        assert required in gate_run

    # Build job must not duplicate tar/syft/trivy/docker-save shell logic.
    build_text = json.dumps(steps)
    for duplicated in (
        "docker/build-push-action@",
        "docker save",
        "ghcr.io/anchore/syft:",
        "ghcr.io/aquasecurity/trivy:",
        "--directory apps/web/dist",
    ):
        assert duplicated not in build_text


def test_expose_gha_cache_action_forwards_only_cache_variables() -> None:
    action_dir = LOCAL_ACTIONS / "expose-gha-cache"
    action_yaml = yaml.safe_load(
        (action_dir / "action.yml").read_text(encoding="utf-8")
    )
    assert action_yaml["runs"]["using"] == "node24"
    script_path = action_dir / action_yaml["runs"]["main"]
    assert script_path.is_file()

    node_bin = shutil.which("node")
    assert node_bin is not None
    with tempfile.TemporaryDirectory() as temporary:
        env_file = Path(temporary) / "github_env"
        env_file.write_text("", encoding="utf-8")
        completed = subprocess.run(  # noqa: S603 - executes checked-in local action
            [node_bin, str(script_path)],
            env={
                "PATH": os.environ.get("PATH", ""),
                "GITHUB_ENV": str(env_file),
                "ACTIONS_CACHE_URL": "https://cache.example/",
                "ACTIONS_RESULTS_URL": "https://results.example/",
                "ACTIONS_CACHE_SERVICE_V2": "true",
                "ACTIONS_RUNTIME_TOKEN": "super-secret-token",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "must-not-leak",
            },
            capture_output=True,
            text=True,
            check=True,
        )
        assert "::add-mask::super-secret-token" in completed.stdout
        exported = env_file.read_text(encoding="utf-8")
        assert "ACTIONS_CACHE_URL<<" in exported
        assert "https://cache.example/" in exported
        assert "ACTIONS_RESULTS_URL<<" in exported
        assert "https://results.example/" in exported
        assert "ACTIONS_CACHE_SERVICE_V2<<" in exported
        assert "ACTIONS_RUNTIME_TOKEN<<" in exported
        assert "super-secret-token" in exported
        assert "ACTIONS_ID_TOKEN_REQUEST_TOKEN" not in exported
        assert "must-not-leak" not in exported


def test_release_injects_exact_research_code_and_environment_lock() -> None:
    """The backend image must bind research evidence to the release commit and lock."""
    dockerfile = (ROOT / "deploy" / "docker" / "Dockerfile").read_text()
    assert "DITTO_RESEARCH_CODE_VERSION=${DITTO_GIT_SHA}" in dockerfile
    assert "ARG DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH" in dockerfile
    assert (
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH}"
        in dockerfile
    )

    # Build args come from artifact_gate (no unused identity output).
    workflow = _workflow("release.yml")
    steps = workflow["jobs"]["build"]["steps"]
    identity_script = next(
        step["run"] for step in steps if step.get("id") == "identity"
    )
    assert "environment_lock_sha256=" not in identity_script

    build_args = artifact_gate._docker_build_arguments(
        "docker",
        image_tag="ditto-release:" + "a" * 40,
        image_id_file=Path("/tmp/image-id.txt"),
        release=artifact_gate.ReleaseCoordinates(
            product_version="1.2.3",
            git_sha="a" * 40,
            api_contract_version="v1",
            api_contract_sha256="b" * 64,
        ),
        environment_lock_sha="e" * 64,
        buildx_cache_scope="ditto-release",
    )
    assert f"DITTO_GIT_SHA={'a' * 40}" in build_args
    assert f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={'e' * 64}" in build_args


def test_docker_runtime_is_digest_pinned_non_root_and_readyz_gated() -> None:
    dockerfile = (ROOT / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    from_lines = [
        line.strip() for line in dockerfile.splitlines() if line.startswith("FROM ")
    ]
    assert len(from_lines) >= 2
    assert all(re.search(r"@sha256:[0-9a-f]{64}", line) for line in from_lines)
    # Builder and python-runtime must stay on Debian 13 (trixie) matching distroless.
    assert "slim-bookworm" not in dockerfile
    trixie_lines = [line for line in from_lines if "slim-trixie@sha256:" in line]
    assert len(trixie_lines) == 2
    assert "debian13@sha256:" in dockerfile
    # Split third-party dependencies into a cached BuildKit layer before copying src.
    assert "--mount=type=cache,target=/root/.cache/uv" in dockerfile
    assert "--no-install-workspace" in dockerfile
    workspace = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    members = workspace["tool"]["uv"]["workspace"]["members"]
    no_install_idx = dockerfile.index("--no-install-workspace")
    for member in members:
        manifest_copy = f"COPY {member}/pyproject.toml ./{member}/pyproject.toml"
        assert manifest_copy in dockerfile
        assert dockerfile.index(manifest_copy) < no_install_idx
    assert re.search(r"^USER (?!root|0(?:\D|$))", dockerfile, re.MULTILINE)
    assert "/readyz" in dockerfile
    assert "DITTO_DATA_ROOT" not in dockerfile
    assert "org.opencontainers.image.revision" in dockerfile
    assert "io.ditto.api-contract.sha256" in dockerfile
    for name in ("DITTO_CONFIG_ROOT", "DITTO_STATE_ROOT", "DITTO_CACHE_ROOT"):
        assert name in dockerfile


def test_container_readiness_smoke_uses_runtime_only_offline_credential() -> None:
    """A secret-free image is ready only after deployment supplies a credential."""
    workflow = _workflow("deep-ci.yml")
    steps = workflow["jobs"]["container-smoke"]["steps"]
    assert any(
        str(step.get("uses", "")).startswith("docker/setup-buildx-action@")
        for step in steps
    )
    assert any(
        step.get("uses") == "./.github/actions/expose-gha-cache" for step in steps
    )
    assert any(
        step.get("run")
        == "uv run --no-sync python -m tooling.release.artifact_gate "
        + "--buildx-cache-scope ditto-ci"
        for step in steps
    )
    # 深度层单次共享构建（local-179 Batch 0B）：container-smoke 切为 workspace: python，
    # 下载 deep-web-build 产出的 apps/web/dist 后直接走 artifact_gate。
    setup_step = next(
        step
        for step in steps
        if step.get("uses") == "./.github/actions/setup-toolchain"
    )
    assert setup_step.get("with", {}).get("workspace") == "python"
    assert any(
        "download-artifact@" in str(step.get("uses", ""))
        and "deep-web-dist-" in str(step.get("with", {}).get("name", ""))
        and step.get("with", {}).get("path") == "apps/web/dist"
        for step in steps
    )
    assert not any(step.get("run") == "task web-build" for step in steps)
    # Runtime credentials, exact identity and immutable build/export/smoke binding
    # are exercised by test_artifact_gate, rather than duplicated shell snippets.
    dockerfile = (ROOT / "deploy" / "docker" / "Dockerfile").read_text()
    assert "ARG TUSHARE_TOKEN" not in dockerfile
    assert "ENV TUSHARE_TOKEN" not in dockerfile

    production_config = (ROOT / "config" / "production" / "data_source.env").read_text()
    assert "TUSHARE_TOKEN=your_token_here" not in production_config

    compose_raw = (ROOT / "deploy" / "docker" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert "/bin/sh" not in compose_raw
    compose = yaml.safe_load(compose_raw)
    for service_name in ("ditto-api", "ditto-job"):
        service = compose["services"][service_name]
        token_input = service["environment"]["TUSHARE_TOKEN"]
        assert token_input.startswith("${TUSHARE_TOKEN:?")
        health_test = service["healthcheck"]["test"]
        assert health_test[:2] == ["CMD", "/usr/local/bin/python"]
        assert "127.0.0.1:" in health_test[3]
        assert "status == 200" in health_test[3]
    job = compose["services"]["ditto-job"]
    assert job["entrypoint"] == [
        "/usr/local/bin/python",
        "-m",
        "ditto_apps.jobs.container_runner",
    ]
    assert job["environment"]["DITTO_PREFECT_WORK_POOL"] == (
        "${DITTO_PREFECT_WORK_POOL:-default}"
    )
    assert job["command"] == ["--pool", "${DITTO_PREFECT_WORK_POOL:-default}"]
    assert job["stop_grace_period"] == "15s"


def test_checked_in_deploy_images_are_immutable() -> None:
    violations: list[str] = []
    for compose_path in sorted((ROOT / "deploy").rglob("docker-compose.yml")):
        for line_number, line in enumerate(compose_path.read_text().splitlines(), 1):
            stripped = line.strip()
            if not stripped.startswith("image:"):
                continue
            reference = stripped.removeprefix("image:").strip()
            if reference.startswith("${DITTO_IMAGE:"):
                continue
            if not re.search(r"@sha256:[0-9a-f]{64}$", reference):
                violations.append(f"{compose_path.relative_to(ROOT)}:{line_number}")
    assert violations == []


def test_codeowners_and_renovate_are_canonical() -> None:
    codeowners_path = ROOT / ".github" / "CODEOWNERS"
    assert codeowners_path.is_file()
    codeowners = codeowners_path.read_text(encoding="utf-8")
    assert "@Chevy7" in codeowners
    assert "@ChevyWang" not in codeowners
    assert "@chevy" not in codeowners
    assert not (ROOT / ".github" / "CODEOWNER").exists()
    assert not (ROOT / ".github" / "dependabot.yml").exists()
    assert not (ROOT / ".github" / "dependabot.md").exists()
    renovate = json.loads((ROOT / ".github" / "renovate.json").read_text())
    assert set(renovate["enabledManagers"]) >= {
        "github-actions",
        "dockerfile",
        "docker-compose",
        "npm",
        "pep621",
        "pre-commit",
        "custom.regex",
    }
    # Renovate pre-commit manager defaults to disabled even when in enabledManagers.
    assert renovate.get("pre-commit") == {"enabled": True}
    assert renovate["automerge"] is False

    docker_custom_managers = [
        manager
        for manager in renovate.get("customManagers", [])
        if manager.get("customType") == "regex"
        and manager.get("datasourceTemplate") == "docker"
    ]
    assert len(docker_custom_managers) == 1
    scanner_manager = docker_custom_managers[0]
    assert scanner_manager.get("versioningTemplate") == "docker"
    file_patterns = [
        re.compile(pattern.strip("/"))
        for pattern in scanner_manager["managerFilePatterns"]
    ]
    target_files = [
        ".github/workflows/security.yml",
        "tooling/release/artifact_gate.py",
    ]
    for relative_path in target_files:
        assert any(pattern.search(relative_path) for pattern in file_patterns), (
            f"Renovate managerFilePatterns missed {relative_path}"
        )

    matched_images: dict[str, tuple[str, str]] = {}
    for raw_pattern in scanner_manager["matchStrings"]:
        py_pattern = re.compile(
            re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", raw_pattern)
        )
        for relative_path in target_files:
            content = (ROOT / relative_path).read_text(encoding="utf-8")
            for match in py_pattern.finditer(content):
                dep_name = match.group("depName")
                current_value = match.group("currentValue")
                current_digest = match.group("currentDigest")
                assert current_value
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", current_digest)
                matched_images[dep_name] = (current_value, current_digest)

    assert set(matched_images) == {
        "docker.io/zricethezav/gitleaks",
        "ghcr.io/google/osv-scanner",
        "docker.io/lycheeverse/lychee",
        "ghcr.io/aquasecurity/trivy",
        "ghcr.io/anchore/syft",
    }

    container_rule = next(
        rule
        for rule in renovate["packageRules"]
        if rule.get("groupName") == "container-images"
    )
    assert {"dockerfile", "docker-compose", "custom.regex"} <= set(
        container_rule["matchManagers"]
    )
    assert container_rule.get("matchDatasources") == ["docker"]
    assert container_rule.get("pinDigests") is True

    gitleaks_rule = next(
        rule for rule in renovate["packageRules"] if rule.get("groupName") == "gitleaks"
    )
    assert "docker.io/zricethezav/gitleaks" in gitleaks_rule["matchPackageNames"]
    assert any(
        "gitleaks/gitleaks" in name for name in gitleaks_rule["matchPackageNames"]
    )


def test_root_ci_includes_security_and_built_artifact_gates() -> None:
    workspace = yaml.safe_load((ROOT / "Taskfile.yml").read_text(encoding="utf-8"))
    tasks = workspace["tasks"]
    ci_dependencies = set(_dependencies(tasks["ci"]))

    assert "artifact-gate" in ci_dependencies
    assert "web-ci" in _dependencies(tasks["artifact-gate"])


def test_web_ci_uses_the_canonical_root_task() -> None:
    """Hosted and local full Web validation must use the canonical Task task."""
    workflow = _workflow("ci.yml")
    web_job = workflow["jobs"]["web-quality"]
    uses = {step.get("uses") for step in web_job["steps"]}
    assert any(
        isinstance(reference, str) and reference == "./.github/actions/setup-toolchain"
        for reference in uses
    )
    commands = {step.get("run") for step in web_job["steps"]}
    assert "task web-quality" in commands
    assert "bun --cwd apps/web run ci" not in commands


def test_web_composite_validation_is_owned_only_by_task() -> None:
    workspace = yaml.safe_load((ROOT / "Taskfile.yml").read_text(encoding="utf-8"))
    scripts = json.loads((ROOT / "apps/web/package.json").read_text())["scripts"]
    assert "check" not in scripts
    assert "ci" not in scripts
    tasks = workspace["tasks"]
    assert not _command(tasks["check-web"])
    assert not _command(tasks["web-ci"])

    def leaves(name: str) -> set[str]:
        task = tasks[name]
        deps = _dependencies(task)
        return {name} | set().union(*(leaves(dep) for dep in deps))

    static = {
        "web-lint",
        "web-type",
        "web-architecture",
        "web-product-check",
        "web-token-check",
    }
    assert static | {"web-test"} <= leaves("check-web")
    assert static | {"web-coverage", "web-build"} <= leaves("web-ci")
    assert "web-prototype" not in tasks
    assert "web-test" not in leaves("web-ci")


def test_workspace_packages_use_uv_build_and_preserve_package_data(
    tmp_path: Path,
) -> None:
    """All 12 workspace packages use uv_build, unified Python, and ship data files."""
    import zipfile

    from tooling.dev.toolchain import uv_requirement_satisfied

    root_manifest = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    members = root_manifest["tool"]["uv"]["workspace"]["members"]
    assert len(members) == 12

    dockerfile_text = (ROOT / "deploy" / "docker" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    uv_image_match = re.search(
        r"^FROM\s+ghcr\.io/astral-sh/uv:(?P<version>\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}\s+AS\s+uv\s*$",
        dockerfile_text,
        re.MULTILINE,
    )
    assert uv_image_match is not None, "Dockerfile must pin ghcr.io/astral-sh/uv"
    docker_uv_version = uv_image_match.group("version")
    root_uv_req = root_manifest["tool"]["uv"]["required-version"]
    assert uv_requirement_satisfied(docker_uv_version, root_uv_req), (
        f"Dockerfile uv:{docker_uv_version} violates root required-version "
        f"{root_uv_req}"
    )

    for member in members:
        manifest_path = ROOT / member / "pyproject.toml"
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        project = manifest["project"]
        assert project["requires-python"] == ">=3.13,<3.14", member
        build_system = manifest["build-system"]
        assert build_system["build-backend"] == "uv_build", member
        requires = build_system["requires"]
        assert requires == ["uv_build>=0.12.7,<0.13"], member
        uv_build_spec = requires[0].removeprefix("uv_build")
        assert uv_requirement_satisfied(docker_uv_version, uv_build_spec), (
            f"Dockerfile uv:{docker_uv_version} violates {member} uv_build "
            f"spec {uv_build_spec}"
        )
        assert "setuptools" not in manifest.get("tool", {}), member

    uv_bin = shutil.which("uv")
    assert uv_bin is not None
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    for member in members:
        subprocess.run(  # noqa: S603 - fixed uv build over repo workspace member
            [
                uv_bin,
                "build",
                "--wheel",
                "--offline",
                "--out-dir",
                str(wheel_dir),
                member,
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )

    wheels = sorted(wheel_dir.glob("*.whl"))
    assert len(wheels) == len(members)
    for wheel in wheels:
        package_dir = wheel.name.split("-", maxsplit=1)[0]
        with zipfile.ZipFile(wheel) as archive:
            names = set(archive.namelist())
        assert f"{package_dir}/py.typed" in names, wheel.name

    data_wheels = sorted(wheel_dir.glob("ditto_data-*.whl"))
    apps_wheels = sorted(wheel_dir.glob("ditto_apps-*.whl"))
    assert len(data_wheels) == 1
    assert len(apps_wheels) == 1

    with zipfile.ZipFile(data_wheels[0]) as archive:
        data_names = set(archive.namelist())
    assert {
        "ditto_data/scripts/schema.sql",
        "ditto_data/state/schema_v2.sql",
    } <= data_names

    expected_templates = {
        path.relative_to(ROOT / "apps" / "backend" / "src").as_posix()
        for path in (
            ROOT
            / "apps"
            / "backend"
            / "src"
            / "ditto_apps"
            / "registry"
            / "infra"
            / "notification_templates"
        ).glob("*.j2")
    }
    assert len(expected_templates) >= 10
    with zipfile.ZipFile(apps_wheels[0]) as archive:
        apps_names = set(archive.namelist())
    assert expected_templates <= apps_names
