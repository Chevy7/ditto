"""Fault-injection and contract tests for shadow-only verification receipts."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tooling.agent_harness import runner, shadow_receipt


def _seed_mini_repo(root: Path) -> None:
    """Create a minimal multi-stack repository tree for closed-input tests."""
    files = {
        ".codex/hooks.json": '{"hooks":{}}\n',
        ".github/workflows/deep-ci.yml": "name: Deep CI\n",
        ".knowledge-policy.toml": 'machine_inputs = ["contracts/openapi/v1.json"]\n',
        ".redocly.yaml": "extends: []\n",
        ".zcode/config.json": '{"hooks":{"enabled":true}}\n',
        "AGENTS.md": "# Root\n",
        "CONTEXT.md": "# Context\n",
        "Taskfile.yml": "version: '3'\n",
        "package.json": '{"name":"ditto","version":"0.1.0"}\n',
        "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
        "pnpm-workspace.yaml": "packages:\n  - apps/web\n",
        "pyproject.toml": '[project]\nname = "ditto"\nversion = "0.1.0"\n',
        "tach.toml": 'source_roots = ["packages/risk/src", "apps/backend/src"]\n',
        "uv.lock": "version = 1\n",
        ".agents/skills/ditto-pit-safety/SKILL.md": "# PIT\n",
        "config/default/settings.toml": "mode = 'local'\n",
        "contracts/openapi/v1.json": '{"openapi":"3.1.0"}\n',
        "docs/architecture/ref.md": "# Ref\n",
        "docs/engineering/testing.md": "# Testing\n",
        "packages/data/src/ditto_data/coverage/fixture.json": '{"v":1}\n',
        "packages/risk/src/ditto_risk/__init__.py": "",
        "packages/risk/src/ditto_risk/rules.py": "LIMIT = 10\n",
        "packages/risk/tests/test_rules.py": "def test_ok():\n    assert True\n",
        "tests/system/fixtures/shared_seed.py": "SEED_VALUE = 'alpha'\n",
        "tests/system/today-markets-v2.spec.ts": "export const spec = 1;\n",
        "tooling/dev/supervisor.py": "TIMEOUT = 30\n",
        "tooling/dev/system_tests.py": "WORKERS = 2\n",
        "tooling/dev/toolchain.py": "NODE = '24'\n",
        "tooling/quality/tests/frontend_gates.test.mjs": "export const g = 1;\n",
        "apps/web/package.json": '{"name":"@ditto/web","version":"0.1.0"}\n',
        "apps/web/src/routeTree.gen.ts": "export const routeTree = {};\n",
        "apps/web/src/lib/calc.ts": "export const x = 1;\n",
        "apps/web/src/lib/calc.test.ts": "export const t = 1;\n",
    }
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _clean_env(**extra: str) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "TZ": "UTC", **extra}


_DEFAULT_STEPS: tuple[shadow_receipt.StepSpec, ...] = (
    ("check-static", ("task", "check-static"), ""),
    ("check-tests", ("task", "check-tests"), ""),
)


def _observe_run(
    root: Path,
    *,
    scope: str = "full",
    steps: tuple[shadow_receipt.StepSpec, ...] = _DEFAULT_STEPS,
    event: str = "verify-push",
    env: dict[str, str] | None = None,
    ok: bool = True,
    completed: bool = True,
    escalated: bool = False,
    duration_ms: int = 12_500,
    today: str = "2026-12-25",
    mutate_mid_run: Callable[[], object] | None = None,
) -> shadow_receipt.ShadowRecord:
    eff_env = _clean_env() if env is None else env
    obs = shadow_receipt.ShadowObserver.begin(
        root,
        scope=scope,
        steps=steps,
        event=event,
        env=eff_env,
        today=today,
    )
    if mutate_mid_run is not None:
        mutate_mid_run()
    rec = obs.finish(
        ok=ok,
        completed=completed,
        escalated=escalated,
        duration_ms=duration_ms,
        head_sha="abcdef123456",
        dirty=False,
        today=today,
    )
    assert rec is not None
    return rec


def test_shadow_receipt_per_step_hits_net_savings_and_never_skips(
    tmp_path: Path,
) -> None:
    assert shadow_receipt.EXECUTION_SKIP_ENABLED is False
    _seed_mini_repo(tmp_path)

    r1 = _observe_run(tmp_path, duration_ms=15_000)
    assert (r1.verdict, r1.miss_reason, r1.predicted_hit, r1.discrepancy) == (
        "miss",
        "no_prior_receipt",
        False,
        False,
    )
    assert r1.step_hits == ()
    assert r1.net_critical_path_saved_ms == -r1.hashing_overhead_ms

    r2 = _observe_run(tmp_path, duration_ms=14_800)
    assert (r2.verdict, r2.miss_reason, r2.predicted_hit, r2.discrepancy) == (
        "shadow_hit_confirmed",
        "",
        True,
        False,
    )
    assert r2.step_hits == ("check-static", "check-tests")
    assert r2.potential_saved_ms == 14_800
    assert r2.net_critical_path_saved_ms == 14_800 - r2.hashing_overhead_ms
    assert r2.net_critical_path_saved_ms > 0

    summary = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert summary["execution_skip_enabled"] is False
    assert summary["observed_runs"] == 2
    assert summary["shadow_hits"] == 1
    assert summary["shadow_misses"] == 1
    assert summary["false_positives"] == 0
    assert (
        summary["total_hashing_overhead_ms"]
        == r1.hashing_overhead_ms + r2.hashing_overhead_ms
    )
    assert summary["net_critical_path_saved_ms"] == (
        14_800 - (r1.hashing_overhead_ms + r2.hashing_overhead_ms)
    )
    assert summary["promotion_gate_ready"] is False


def test_shadow_receipt_closed_inputs_across_all_domains_symlinks_and_env(
    tmp_path: Path,
) -> None:
    _seed_mini_repo(tmp_path)
    env = _clean_env(DITTO_SECRET_TOKEN="super-secret-value-never-log")

    # Full domain baseline + secret hygiene.
    assert _observe_run(tmp_path, env=env).verdict == "miss"
    assert _observe_run(tmp_path, env=env).verdict == "shadow_hit_confirmed"
    cache_dir = tmp_path / ".cache/ditto-agent-harness"
    for fname in ("shadow_receipts.jsonl", "shadow_receipt_state.json"):
        assert "super-secret-value-never-log" not in (cache_dir / fname).read_text(
            encoding="utf-8"
        )

    # Full domain mutations that must ALL miss:
    full_mutations: list[Callable[[], object]] = [
        # Cross-dir backend fixture seed 1-char edit.
        lambda: (tmp_path / "tests/system/fixtures/shared_seed.py").write_text(
            "SEED_VALUE = 'alphb'\n", encoding="utf-8"
        ),
        # Supervisor script edit.
        lambda: (tmp_path / "tooling/dev/supervisor.py").write_text(
            "TIMEOUT = 31\n", encoding="utf-8"
        ),
        # Untracked root .py and shared-asset .py files (checked by `ruff check .`).
        lambda: (tmp_path / "stray_root.py").write_text("x = 1\n", encoding="utf-8"),
        lambda: (tmp_path / "config/stray_cfg.py").write_text(
            "x = 1\n", encoding="utf-8"
        ),
        # Deep domain dir named `coverage` (must NOT be blanket-pruned).
        lambda: (
            tmp_path / "packages/data/src/ditto_data/coverage/fixture.json"
        ).write_text('{"v":2}\n', encoding="utf-8"),
        # Workflow, Redocly, hooks, docs, routeTree.gen.ts.
        lambda: (tmp_path / ".github/workflows/deep-ci.yml").write_text(
            "name: Deep CI v2\n", encoding="utf-8"
        ),
        lambda: (tmp_path / ".redocly.yaml").write_text(
            "extends: [recommended]\n", encoding="utf-8"
        ),
        lambda: (tmp_path / ".codex/hooks.json").write_text(
            '{"hooks":{"Stop":[]}}\n', encoding="utf-8"
        ),
        lambda: (tmp_path / "docs/engineering/testing.md").write_text(
            "# Testing v2\n", encoding="utf-8"
        ),
        lambda: (tmp_path / "apps/web/src/routeTree.gen.ts").write_text(
            "export const routeTree = { v: 2 };\n", encoding="utf-8"
        ),
    ]
    for mutate in full_mutations:
        mutate()
        rec = _observe_run(tmp_path, env=env)
        assert (rec.verdict, rec.miss_reason) == ("miss", "input_digest_changed")

    # Same-size & same-mtime 1-byte tamper -> MISS.
    rules = tmp_path / "packages/risk/src/ditto_risk/rules.py"
    orig_st = rules.stat()
    rules.write_text("LIMIT = 20\n", encoding="utf-8")
    os.utime(rules, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
    assert rules.stat().st_size == orig_st.st_size
    assert rules.stat().st_mtime_ns == orig_st.st_mtime_ns
    assert _observe_run(tmp_path, env=env).miss_reason == "input_digest_changed"

    # Implicit test-system reuse must hash apps/web/dist/assets/* too.
    dist_asset = tmp_path / "apps/web/dist/assets/index-abc.js"
    dist_asset.parent.mkdir(parents=True, exist_ok=True)
    dist_asset.write_text("console.log(1);\n", encoding="utf-8")
    sys_steps: tuple[shadow_receipt.StepSpec, ...] = (
        ("task:test-system", ("task", "test-system"), ""),
    )
    assert _observe_run(tmp_path, steps=sys_steps, env=env).verdict == "miss"
    assert (
        _observe_run(tmp_path, steps=sys_steps, env=env).verdict
        == "shadow_hit_confirmed"
    )
    dist_asset.write_text("console.log(2);\n", encoding="utf-8")
    assert (
        _observe_run(tmp_path, steps=sys_steps, env=env).miss_reason
        == "input_digest_changed"
    )

    # Env var toggle (MARKER_DUMP / DITTO_ENVIRONMENT) & cross-day rollover -> MISS.
    assert (
        _observe_run(tmp_path, env={**env, "MARKER_DUMP": "1"}).miss_reason
        == "input_digest_changed"
    )
    assert (
        _observe_run(
            tmp_path, env={**env, "MARKER_DUMP": "1"}, today="2026-12-26"
        ).miss_reason
        == "input_digest_changed"
    )

    # Web + composed harness-validate step MUST hash .agents/, docs/, routeTree,
    # frontend_gates.test.mjs, and toolchain.py.
    web_steps: tuple[shadow_receipt.StepSpec, ...] = (
        ("route-tree-freshness", ("pnpm", "run", "routes:check"), "apps/web"),
        ("harness-validate", ("task", "harness-validate"), ""),
        (
            "web-tests",
            ("pnpm", "exec", "vitest", "run", "src/lib/calc.test.ts"),
            "apps/web",
        ),
    )
    assert (
        _observe_run(tmp_path, scope="web", steps=web_steps, env=env).verdict == "miss"
    )
    assert (
        _observe_run(tmp_path, scope="web", steps=web_steps, env=env).verdict
        == "shadow_hit_confirmed"
    )
    for rel, body in (
        (".agents/skills/ditto-pit-safety/SKILL.md", "# PIT v2\n"),
        ("docs/architecture/ref.md", "# Ref v2\n"),
        ("tooling/quality/tests/frontend_gates.test.mjs", "export const g = 2;\n"),
        ("tooling/dev/toolchain.py", "NODE = '25'\n"),
        ("apps/web/src/routeTree.gen.ts", "export const routeTree = { v: 3 };\n"),
    ):
        (tmp_path / rel).write_text(body, encoding="utf-8")
        r = _observe_run(tmp_path, scope="web", steps=web_steps, env=env)
        assert (r.verdict, r.miss_reason) == ("miss", "input_digest_changed"), rel

    # File symlink target mutation -> MISS; symlinked directory -> unhashable_input.
    ext_target = tmp_path.parent / "external_contract.json"
    ext_target.write_text('{"v":1}\n', encoding="utf-8")
    link_file = tmp_path / "contracts/openapi/linked.json"
    link_file.symlink_to(ext_target)
    assert (
        _observe_run(tmp_path, scope="web", steps=web_steps, env=env).verdict == "miss"
    )
    ext_target.write_text('{"v":2}\n', encoding="utf-8")
    assert (
        _observe_run(tmp_path, scope="web", steps=web_steps, env=env).miss_reason
        == "input_digest_changed"
    )
    link_file.unlink()
    ext_target.unlink()

    ext_dir = tmp_path.parent / "external_dir"
    ext_dir.mkdir()
    link_dir = tmp_path / "apps/web/src/linked_dir"
    link_dir.symlink_to(ext_dir)
    r_symdir = _observe_run(tmp_path, scope="web", steps=web_steps, env=env)
    assert (r_symdir.verdict, r_symdir.miss_reason) == ("miss", "unhashable_input")
    link_dir.unlink()
    ext_dir.rmdir()


def test_shadow_receipt_durable_invalidation_concurrency_abort_and_corruption(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_mini_repo(tmp_path)

    # Mid-run mutation clears/avoids caching.
    r_mut = _observe_run(
        tmp_path,
        mutate_mid_run=lambda: (
            tmp_path / "packages/risk/src/ditto_risk/rules.py"
        ).write_text("LIMIT = 99\n", encoding="utf-8"),
    )
    assert (r_mut.verdict, r_mut.miss_reason) == ("miss", "mid_run_mutation")

    # Concurrent overlapping runs: both begin with NO prior receipt; Run B must
    # NOT become a phantom hit OR a false positive when Run A finishes first.
    env = _clean_env()
    obs_a = shadow_receipt.ShadowObserver.begin(
        tmp_path, scope="full", steps=_DEFAULT_STEPS, env=env, today="2026-12-25"
    )
    obs_b = shadow_receipt.ShadowObserver.begin(
        tmp_path, scope="full", steps=_DEFAULT_STEPS, env=env, today="2026-12-25"
    )
    rec_a = obs_a.finish(ok=True, duration_ms=1000, today="2026-12-25")
    rec_b = obs_b.finish(ok=False, duration_ms=1000, today="2026-12-25")
    assert rec_a is not None
    assert rec_a.verdict == "miss"
    assert rec_b is not None
    assert (rec_b.verdict, rec_b.discrepancy) == ("miss", False)

    # Aborted run (Ctrl-C / completed=False) on a primed receipt must NOT poison scheme.
    assert _observe_run(tmp_path, ok=True).verdict == "miss"
    r_abort = _observe_run(tmp_path, ok=False, completed=False)
    assert (r_abort.verdict, r_abort.miss_reason, r_abort.discrepancy) == (
        "miss",
        "aborted",
        False,
    )
    assert _observe_run(tmp_path, ok=True).verdict == "shadow_hit_confirmed"

    # Real false positive permanently writes durable sentinel.
    r_fp = _observe_run(tmp_path, ok=False, duration_ms=9_000)
    assert (r_fp.verdict, r_fp.predicted_hit, r_fp.discrepancy) == (
        "shadow_hit_false_positive",
        True,
        True,
    )
    cache_dir = tmp_path / ".cache/ditto-agent-harness"
    assert (cache_dir / "shadow_receipt_invalidated.json").is_file()

    # Even if state file is corrupted OR deleted, invalidation stays permanent.
    (cache_dir / "shadow_receipt_state.json").write_text("{broken", encoding="utf-8")
    r_corrupt1 = _observe_run(tmp_path, ok=True)
    r_corrupt2 = _observe_run(tmp_path, ok=True)
    assert r_corrupt1.verdict == "miss"
    assert r_corrupt2.verdict == "miss"

    (cache_dir / "shadow_receipt_state.json").unlink()
    assert _observe_run(tmp_path, ok=True).miss_reason == "scheme_invalidated"

    assert shadow_receipt.main(["summary", "--root", str(tmp_path)]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["false_positives"] == 1
    assert cli_out["scheme_invalidated"] is True
    assert cli_out["promotion_gate_ready"] is False
    assert cli_out["execution_skip_enabled"] is False


def test_promotion_gate_requires_30_passing_code_candidates_and_real_hits(
    tmp_path: Path,
) -> None:
    _seed_mini_repo(tmp_path)
    rules = tmp_path / "packages/risk/src/ditto_risk/rules.py"

    # 30 failing code runs + 0 hits must NEVER open the promotion gate.
    for i in range(30):
        rules.write_text(f"LIMIT = {i}\n", encoding="utf-8")
        _observe_run(tmp_path, ok=False, duration_ms=500)
    s_fail = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert s_fail["unique_candidates"] == 0
    assert s_fail["promotion_gate_ready"] is False

    # 30 distinct passing code candidates with 0 hits -> still NOT ready.
    for i in range(30):
        rules.write_text(f"LIMIT = {100 + i}\n", encoding="utf-8")
        _observe_run(tmp_path, ok=True, duration_ms=2_000)
    s_no_hit = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert s_no_hit["unique_candidates"] == 30
    assert s_no_hit["shadow_hits"] == 0
    assert s_no_hit["promotion_gate_ready"] is False

    # 1 confirmed shadow hit whose savings exceed all miss+hit hashing overhead
    # -> promotion_gate_ready becomes True, while EXECUTION_SKIP_ENABLED stays False.
    r_hit = _observe_run(tmp_path, ok=True, duration_ms=60_000)
    assert r_hit.verdict == "shadow_hit_confirmed"
    s_ready = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert s_ready["consecutive_passing_candidates"] == 30
    assert s_ready["net_critical_path_saved_ms"] > 0
    assert s_ready["promotion_gate_ready"] is True
    assert s_ready["execution_skip_enabled"] is False

    # Injecting corrupt non-UTF-8 bytes into shadow_receipts.jsonl fails closed.
    log_path = tmp_path / ".cache/ditto-agent-harness/shadow_receipts.jsonl"
    log_path.write_bytes(log_path.read_bytes() + b"\xff\xfe\n")
    s_bad = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert s_bad["scheme_invalidated"] is True
    assert s_bad["consecutive_passing_candidates"] == 0
    assert s_bad["promotion_gate_ready"] is False


def test_e4_interleaved_failures_negative_net_savings_and_adjacent_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4 primary example & adjacent boundaries for full-cost net savings and streak."""
    # Fake monotonic clock: every ShadowObserver.begin costs 150ms and every
    # ShadowObserver.finish costs 150ms -> deterministic 300ms hashing_overhead_ms!
    clock_ticks = [0.0]

    def _fake_monotonic() -> float:
        val = clock_ticks[0]
        clock_ticks[0] += 0.150
        return val

    monkeypatch.setattr(shadow_receipt.time, "monotonic", _fake_monotonic)

    # E4 Primary Example: 30 distinct passing candidates interleaved with 29
    # failing runs on other candidates, followed by 1 hit (60 runs * 300ms = 18000ms
    # hashing overhead, 1000ms potential saved -> net -17000ms, gate False).
    primary_repo = tmp_path / "e4_primary"
    _seed_mini_repo(primary_repo)
    rules = primary_repo / "packages/risk/src/ditto_risk/rules.py"
    for i in range(29):
        rules.write_text(f"LIMIT = {1000 + i}\n", encoding="utf-8")
        assert _observe_run(primary_repo, ok=True, duration_ms=1_000).verdict == "miss"
        rules.write_text(f"LIMIT = {2000 + i}\n", encoding="utf-8")
        assert _observe_run(primary_repo, ok=False, duration_ms=1_000).verdict == "miss"
    rules.write_text("LIMIT = 1029\n", encoding="utf-8")
    assert _observe_run(primary_repo, ok=True, duration_ms=1_000).verdict == "miss"
    r60 = _observe_run(primary_repo, ok=True, duration_ms=1_000)
    assert r60.verdict == "shadow_hit_confirmed"

    s_primary = shadow_receipt.summarize_shadow_receipts(primary_repo)
    assert s_primary["observed_runs"] == 60
    assert s_primary["unique_candidates"] == 30
    assert s_primary["consecutive_passing_candidates"] == 1
    assert s_primary["shadow_hits"] == 1
    assert s_primary["shadow_misses"] == 59
    assert s_primary["total_hashing_overhead_ms"] == 18_000
    assert s_primary["potential_saved_ms"] == 1_000
    assert s_primary["net_critical_path_saved_ms"] == -17_000
    assert s_primary["promotion_gate_ready"] is False
    assert s_primary["execution_skip_enabled"] is False

    # E4 Adjacent Boundary 1: 30 consecutive passing candidates (zero failures,
    # plus 1 clean Ctrl-C abort which does NOT break the streak), but only 1 small
    # 1000ms hit against 32 * 300ms = 9600ms hashing cost -> net -8600ms, gate False.
    adj_repo = tmp_path / "e4_adjacent"
    _seed_mini_repo(adj_repo)
    adj_rules = adj_repo / "packages/risk/src/ditto_risk/rules.py"
    for i in range(30):
        adj_rules.write_text(f"LIMIT = {3000 + i}\n", encoding="utf-8")
        assert _observe_run(adj_repo, ok=True, duration_ms=1_000).verdict == "miss"
        if i == 14:
            # Clean user abort (completed=False) preserves consecutive passing streak.
            ab = _observe_run(adj_repo, ok=False, completed=False, duration_ms=100)
            assert ab.miss_reason == "aborted"
    assert (
        _observe_run(adj_repo, ok=True, duration_ms=1_000).verdict
        == "shadow_hit_confirmed"
    )
    s_neg_streak = shadow_receipt.summarize_shadow_receipts(adj_repo)
    assert s_neg_streak["consecutive_passing_candidates"] == 30
    assert s_neg_streak["net_critical_path_saved_ms"] < 0
    assert s_neg_streak["promotion_gate_ready"] is False

    # E4 Adjacent Boundary 2: enough confirmed hits on that 30-candidate streak so
    # cumulative confirmed savings strictly exceed all miss + hit hashing overhead
    # -> net_critical_path_saved_ms > 0 and promotion_gate_ready == True (skip False).
    for _ in range(15):
        assert (
            _observe_run(adj_repo, ok=True, duration_ms=1_000).verdict
            == "shadow_hit_confirmed"
        )
    s_pos_streak = shadow_receipt.summarize_shadow_receipts(adj_repo)
    assert s_pos_streak["consecutive_passing_candidates"] == 30
    assert s_pos_streak["total_hashing_overhead_ms"] > 0
    assert (
        s_pos_streak["net_critical_path_saved_ms"]
        == s_pos_streak["potential_saved_ms"]
        - s_pos_streak["total_hashing_overhead_ms"]
    )
    assert s_pos_streak["net_critical_path_saved_ms"] > 0
    assert s_pos_streak["promotion_gate_ready"] is True
    assert s_pos_streak["execution_skip_enabled"] is False

    # E4 Adjacent Boundary 3: a single real failure afterward resets consecutive
    # passing streak to 0 even though net_critical_path_saved_ms remains > 0!
    adj_rules.write_text("LIMIT = 9999\n", encoding="utf-8")
    assert _observe_run(adj_repo, ok=False, duration_ms=1_000).verdict == "miss"
    s_after_fail = shadow_receipt.summarize_shadow_receipts(adj_repo)
    assert s_after_fail["unique_candidates"] == 30
    assert s_after_fail["consecutive_passing_candidates"] == 0
    assert s_after_fail["net_critical_path_saved_ms"] > 0
    assert s_after_fail["promotion_gate_ready"] is False

    # Skills-only confirmed hits MUST NOT open promotion_gate_ready when 0 code
    # hits occurred on the 30 passing code candidates.
    sk_repo = tmp_path / "e4_skills_only_hits"
    _seed_mini_repo(sk_repo)
    sk_rules = sk_repo / "packages/risk/src/ditto_risk/rules.py"
    for i in range(30):
        sk_rules.write_text(f"LIMIT = {5000 + i}\n", encoding="utf-8")
        assert _observe_run(sk_repo, ok=True, duration_ms=1_000).verdict == "miss"
    sk_steps: tuple[shadow_receipt.StepSpec, ...] = (
        ("harness-validate", ("task", "harness-validate"), ""),
    )
    assert (
        _observe_run(
            sk_repo, scope="skills", steps=sk_steps, duration_ms=50_000
        ).verdict
        == "miss"
    )
    assert (
        _observe_run(
            sk_repo, scope="skills", steps=sk_steps, duration_ms=50_000
        ).verdict
        == "shadow_hit_confirmed"
    )
    s_sk = shadow_receipt.summarize_shadow_receipts(sk_repo)
    assert s_sk["consecutive_passing_candidates"] == 30
    assert s_sk["net_critical_path_saved_ms"] > 0
    assert s_sk["promotion_gate_ready"] is False


def test_compaction_preserves_hashing_debt_and_semantic_corruption_invalidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compaction rolls up miss hashing debt; semantic log corruption stays durable."""
    clock_ticks = [0.0]

    def _fake_monotonic() -> float:
        val = clock_ticks[0]
        clock_ticks[0] += 0.150
        return val

    monkeypatch.setattr(shadow_receipt.time, "monotonic", _fake_monotonic)

    # Compaction rollover: evicted pre-tail miss hashing overhead MUST roll into
    # state["archived_totals"] so negative lifetime net savings never flip positive!
    comp_repo = tmp_path / "e4_compaction_debt"
    _seed_mini_repo(comp_repo)
    comp_rules = comp_repo / "packages/risk/src/ditto_risk/rules.py"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(shadow_receipt, "_KEEP_TAIL_LINES", 35)
        mp.setattr(shadow_receipt, "_MAX_LOG_BYTES", 30_000)
        # 40 expensive misses: 40 * 300ms = 12,000ms hashing debt (will be evicted!).
        for i in range(40):
            comp_rules.write_text(f"LIMIT = {7000 + i}\n", encoding="utf-8")
            _observe_run(comp_repo, ok=False, duration_ms=1_000)
        # 30 consecutive passing candidates + 1 hit saving 12,000ms (tail cost:
        # 31 * 300ms = 9,300ms < 12,000ms, but lifetime cost: 71 * 300ms = 21,300ms!).
        for i in range(30):
            comp_rules.write_text(f"LIMIT = {8000 + i}\n", encoding="utf-8")
            _observe_run(comp_repo, ok=True, duration_ms=1_000)
        assert _observe_run(comp_repo, ok=True, duration_ms=12_000).verdict == (
            "shadow_hit_confirmed"
        )
    s_comp = shadow_receipt.summarize_shadow_receipts(comp_repo)
    assert s_comp["observed_runs"] == 71
    assert s_comp["total_hashing_overhead_ms"] == 21_300
    assert s_comp["potential_saved_ms"] == 12_000
    assert s_comp["net_critical_path_saved_ms"] == -9_300
    assert s_comp["promotion_gate_ready"] is False

    # Semantic v1 log corruption (including unhashable list/dict miss_reason,
    # truncated shadow_hit_confirmed missing scope/miss_reason, execution_skipped=True,
    # shadow_hit_confirmed + actual_ok=false, negative hashing_overhead_ms, or compact
    # discrepancy:true) never raises TypeError in summarize_shadow_receipts, never
    # credits saved_ms/code_hits, writes durable sentinel with non-null reason, and
    # stays permanently invalidated even across compaction + state delete!
    for idx, bad_record in enumerate(
        (
            {
                "schema": shadow_receipt.SCHEMA,
                "verdict": "miss",
                "miss_reason": [],
                "actual_ok": True,
                "discrepancy": False,
                "hashing_overhead_ms": 100,
                "potential_saved_ms": 0,
            },
            {
                "schema": shadow_receipt.SCHEMA,
                "verdict": "shadow_hit_confirmed",
                "miss_reason": {},
                "actual_ok": True,
                "discrepancy": False,
                "hashing_overhead_ms": 100,
                "potential_saved_ms": 50_000,
            },
            {
                "schema": shadow_receipt.SCHEMA,
                "verdict": "shadow_hit_confirmed",
                "actual_ok": True,
                "discrepancy": False,
                "hashing_overhead_ms": 100,
                "potential_saved_ms": 50_000,
            },
            {
                "schema": shadow_receipt.SCHEMA,
                "scope": "full",
                "verdict": "shadow_hit_confirmed",
                "miss_reason": "",
                "predicted_hit": True,
                "actual_ok": True,
                "discrepancy": False,
                "execution_skipped": True,
                "hashing_overhead_ms": 100,
                "potential_saved_ms": 50_000,
            },
            {
                "schema": shadow_receipt.SCHEMA,
                "verdict": "shadow_hit_confirmed",
                "actual_ok": False,
                "discrepancy": False,
                "hashing_overhead_ms": 100,
                "potential_saved_ms": 1000,
            },
            {
                "schema": shadow_receipt.SCHEMA,
                "verdict": "miss",
                "actual_ok": True,
                "discrepancy": False,
                "hashing_overhead_ms": -50,
                "potential_saved_ms": 0,
            },
            {
                "schema": shadow_receipt.SCHEMA,
                "verdict": "miss",
                "actual_ok": False,
                "discrepancy": True,
                "hashing_overhead_ms": 100,
                "potential_saved_ms": 0,
            },
        )
    ):
        sem_repo = tmp_path / f"e4_sem_corrupt_{idx}"
        _seed_mini_repo(sem_repo)
        sem_cache = sem_repo / ".cache/ditto-agent-harness"
        sem_cache.mkdir(parents=True, exist_ok=True)
        (sem_cache / "shadow_receipts.jsonl").write_text(
            json.dumps(bad_record, separators=(",", ":")) + "\n", encoding="utf-8"
        )
        s_before = shadow_receipt.summarize_shadow_receipts(sem_repo)
        assert s_before["scheme_invalidated"] is True
        assert s_before["potential_saved_ms"] == 0
        assert s_before["promotion_gate_ready"] is False
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(shadow_receipt, "_KEEP_TAIL_LINES", 2)
            mp.setattr(shadow_receipt, "_MAX_LOG_BYTES", 1_800)
            for _ in range(5):
                _observe_run(sem_repo, ok=True, duration_ms=500)
        sentinel_file = sem_cache / "shadow_receipt_invalidated.json"
        assert sentinel_file.is_file()
        sentinel_payload = json.loads(sentinel_file.read_text("utf-8"))
        assert isinstance(sentinel_payload.get("reason"), str)
        assert sentinel_payload["reason"]
        state_payload = json.loads(
            (sem_cache / "shadow_receipt_state.json").read_text("utf-8")
        )
        assert isinstance(state_payload.get("invalidated_at"), str)
        assert isinstance(state_payload.get("invalidated_reason"), str)
        (sem_cache / "shadow_receipt_state.json").unlink(missing_ok=True)
        s_sem = shadow_receipt.summarize_shadow_receipts(sem_repo)
        assert s_sem["scheme_invalidated"] is True
        assert s_sem["promotion_gate_ready"] is False


def test_runner_integration_no_aliasing_escalation_abort_ci_disable_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_mini_repo(tmp_path)

    # Remote CI (including arbitrary non-empty CI=custom) disables receipts completely.
    for ci_env in (
        _clean_env(CI="true"),
        _clean_env(CI="custom"),
        _clean_env(GITHUB_ACTIONS="true"),
        _clean_env(DITTO_HARNESS_SHADOW_RECEIPTS="0"),
    ):
        obs = shadow_receipt.ShadowObserver.begin(
            tmp_path, scope="full", steps=_DEFAULT_STEPS, env=ci_env
        )
        assert obs.finish(ok=True, duration_ms=100) is None
    assert not (tmp_path / ".cache/ditto-agent-harness/shadow_receipts.jsonl").exists()

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("DITTO_HARNESS_SHADOW_RECEIPTS", raising=False)

    # 1. Distinct command arguments on identical disk state must NOT alias.
    calls: list[list[str]] = []

    def fake_run_cmd(
        cmd: list[str], cwd: Path, env: dict[str, str], cap: bool
    ) -> tuple[int, str]:
        _ = (cwd, env, cap)
        calls.append(list(cmd))
        return 0, "ok"

    monkeypatch.setattr(runner, "_run_cmd", fake_run_cmd)
    monkeypatch.setattr(
        runner,
        "verification_commands",
        lambda _lv, ps, **_k: [["uv", "run", "--no-sync", "pytest", *ps]],
    )
    res_a = runner.run_verification(
        tmp_path, "backend-tests", ["packages/risk/tests/test_a.py"]
    )
    res_b = runner.run_verification(
        tmp_path, "backend-tests", ["packages/risk/tests/test_b.py"]
    )
    res_a2 = runner.run_verification(
        tmp_path, "backend-tests", ["packages/risk/tests/test_a.py"]
    )
    assert res_a.ok is True
    assert res_b.ok is True
    assert res_a2.ok is True
    assert len(calls) == 3  # Real command executed every single time.

    summary = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert summary["observed_runs"] == 3
    assert summary["shadow_hits"] == 1  # Only res_a2 hit res_a; res_b missed.
    assert summary["shadow_misses"] == 2
    assert summary["false_positives"] == 0

    # 2. KeyboardInterrupt in runner must NOT poison scheme_invalidated.
    def raise_interrupt(*_a: object, **_k: object) -> tuple[int, str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_run_cmd", raise_interrupt)
    with pytest.raises(KeyboardInterrupt):
        runner.run_verification(
            tmp_path, "backend-tests", ["packages/risk/tests/test_a.py"]
        )
    assert (
        shadow_receipt.summarize_shadow_receipts(tmp_path)["scheme_invalidated"]
        is False
    )

    # 3. Corrupted >1 MB non-UTF-8 shadow log must NEVER crash a passing runner call,
    #    must write durable sentinel, keep scheme_invalidated=True even on early-miss
    #    compaction, and strictly bound the compacted log <= _MAX_LOG_BYTES.
    monkeypatch.setattr(runner, "_run_cmd", fake_run_cmd)
    log_path = tmp_path / ".cache/ditto-agent-harness/shadow_receipts.jsonl"
    log_path.write_bytes(b"\xff\xfe" * 600_000)
    res_iso = runner.run_verification(
        tmp_path, "backend-tests", ["packages/risk/tests/test_a.py"]
    )
    assert res_iso.ok is True
    assert (
        tmp_path / ".cache/ditto-agent-harness/shadow_receipt_invalidated.json"
    ).is_file()
    assert log_path.stat().st_size <= shadow_receipt._MAX_LOG_BYTES
    assert (
        shadow_receipt.summarize_shadow_receipts(tmp_path)["scheme_invalidated"] is True
    )

    # 4. Corrupt state file alone (without prior false positive) must write durable
    #    sentinel so deleting state afterward cannot reset scheme_invalidated.
    sub_repo = tmp_path / "corrupt_only_repo"
    _seed_mini_repo(sub_repo)
    sub_cache = sub_repo / ".cache/ditto-agent-harness"
    sub_cache.mkdir(parents=True, exist_ok=True)
    (sub_cache / "shadow_receipt_state.json").write_text("{bad", encoding="utf-8")
    r_c = _observe_run(sub_repo, ok=True)
    assert (r_c.verdict, r_c.miss_reason) == ("miss", "corrupt_state")
    assert (sub_cache / "shadow_receipt_invalidated.json").is_file()
    (sub_cache / "shadow_receipt_state.json").unlink()
    assert (
        shadow_receipt.summarize_shadow_receipts(sub_repo)["scheme_invalidated"] is True
    )
    assert _observe_run(sub_repo, ok=True).miss_reason == "scheme_invalidated"

    # 5. Early-miss (aborted) on >1 MB corrupt log must still persist sentinel and
    #    preserve scheme_invalidated=True after compaction.
    ab_repo = tmp_path / "abort_corrupt_repo"
    _seed_mini_repo(ab_repo)
    ab_cache = ab_repo / ".cache/ditto-agent-harness"
    ab_cache.mkdir(parents=True, exist_ok=True)
    (ab_cache / "shadow_receipts.jsonl").write_bytes(
        b"{corrupt\n" + (b"{}\n" * 400_000)
    )
    r_ab = _observe_run(ab_repo, ok=False, completed=False)
    assert (r_ab.verdict, r_ab.miss_reason) == ("miss", "aborted")
    assert (ab_cache / "shadow_receipt_invalidated.json").is_file()
    assert (
        ab_cache / "shadow_receipts.jsonl"
    ).stat().st_size <= shadow_receipt._MAX_LOG_BYTES
    assert (
        shadow_receipt.summarize_shadow_receipts(ab_repo)["scheme_invalidated"] is True
    )

    # 6. run_verification exit-5 escalation records runtime_escalation.
    esc_repo = tmp_path / "rv_esc_repo"
    _seed_mini_repo(esc_repo)
    monkeypatch.setattr(
        runner,
        "verification_commands",
        lambda *_a, **_k: [["task", "test", "--", "--fast", "packages/risk"]],
    )

    def rv_exit5_cmd(
        cmd: list[str], cwd: Path, env_in: dict[str, str], cap: bool
    ) -> tuple[int, str]:
        _ = (cwd, env_in, cap)
        return (5, "no tests") if list(cmd[:2]) == ["task", "test"] else (0, "ok")

    monkeypatch.setattr(runner, "_run_cmd", rv_exit5_cmd)
    res_esc = runner.run_verification(
        esc_repo, "backend", ["packages/risk/src/ditto_risk/rules.py"]
    )
    assert res_esc.ok is True
    esc_lines = [
        json.loads(ln)
        for ln in (esc_repo / ".cache/ditto-agent-harness/shadow_receipts.jsonl")
        .read_text("utf-8")
        .splitlines()
        if ln.strip()
    ]
    assert esc_lines[-1]["miss_reason"] == "runtime_escalation"


def test_run_affected_shadow_distinct_selected_and_escalation_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_mini_repo(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("DITTO_HARNESS_SHADOW_RECEIPTS", raising=False)
    env = _clean_env()

    def _plan(selected_file: str) -> runner.AffectedPlan:
        return runner.AffectedPlan(
            "backend",
            (
                runner.AffectedStep("lint", ["task", "lint"]),
                runner.AffectedStep(
                    "fast-tests",
                    ["task", "test", "--", "--fast", selected_file],
                    "fast",
                ),
            ),
            (),
            (selected_file,),
        )

    def ok_run_cmd(
        cmd: list[str], cwd: Path, env_in: dict[str, str], cap: bool
    ) -> tuple[int, str]:
        _ = (cwd, env_in, cap)
        for tok in cmd:
            if tok.startswith("--junitxml="):
                Path(tok.split("=", 1)[1]).write_text(
                    '<testsuite tests="1" failures="0" errors="0" skipped="0">'
                    '<testcase classname="t" name="ok"/></testsuite>',
                    encoding="utf-8",
                )
        return 0, "ok"

    monkeypatch.setattr(runner, "_run_cmd", ok_run_cmd)
    assert (
        runner.run_affected(tmp_path, _plan("packages/risk/tests/test_a.py"), env) == 0
    )
    assert (
        runner.run_affected(tmp_path, _plan("packages/risk/tests/test_b.py"), env) == 0
    )
    assert (
        runner.run_affected(tmp_path, _plan("packages/risk/tests/test_a.py"), env) == 0
    )

    s1 = shadow_receipt.summarize_shadow_receipts(tmp_path)
    assert s1["observed_runs"] == 3
    assert s1["shadow_hits"] == 1
    assert s1["shadow_misses"] == 2

    # Exit-5 escalation in run_affected must record runtime_escalation and never cache.
    def exit5_fast_cmd(
        cmd: list[str], cwd: Path, env_in: dict[str, str], cap: bool
    ) -> tuple[int, str]:
        _ = (cwd, env_in, cap)
        if any(tok.startswith("--junitxml=") for tok in cmd):
            return 5, "no tests"
        return 0, "ok"

    monkeypatch.setattr(runner, "_run_cmd", exit5_fast_cmd)
    esc_plan = _plan("packages/risk/tests/test_empty.py")
    assert runner.run_affected(tmp_path, esc_plan, env) == 0
    assert runner.run_affected(tmp_path, esc_plan, env) == 0
    log_lines = [
        json.loads(ln)
        for ln in (tmp_path / ".cache/ditto-agent-harness/shadow_receipts.jsonl")
        .read_text("utf-8")
        .splitlines()
        if ln.strip()
    ]
    assert log_lines[-2]["miss_reason"] == "runtime_escalation"
    assert log_lines[-1]["miss_reason"] == "runtime_escalation"
    assert log_lines[-1]["predicted_hit"] is False


def test_shadow_observer_ignores_mutable_runtime_config_in_reused_web_dist(
    tmp_path: Path,
) -> None:
    """Ephemeral port rewrites in ditto-runtime-config.json must not poison hits."""
    _seed_mini_repo(tmp_path)
    dist = tmp_path / "apps/web/dist"
    (dist / "assets").mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<html>ok</html>\n", encoding="utf-8")
    (dist / "ditto-build-metadata.json").write_text("{}\n", encoding="utf-8")
    (dist / "assets/app.js").write_text("console.log(1);\n", encoding="utf-8")
    rt_cfg = dist / "ditto-runtime-config.json"
    rt_cfg.write_text('{"apiOrigin":"http://127.0.0.1:18001"}\n', encoding="utf-8")

    env = {"PATH": os.environ.get("PATH", ""), "DITTO_LOCAL_SYSTEM_WORKERS": "1"}
    steps = (("task:test-system", ("task", "test-system"), ""),)

    obs1 = shadow_receipt.ShadowObserver.begin(
        tmp_path, scope="full", steps=steps, event="verify-push", env=env
    )
    rt_cfg.write_text('{"apiOrigin":"http://127.0.0.1:18099"}\n', encoding="utf-8")
    rec1 = obs1.finish(ok=True, duration_ms=1200)
    assert rec1 is not None
    assert rec1.verdict == "miss"
    assert rec1.miss_reason == "no_prior_receipt"

    obs2 = shadow_receipt.ShadowObserver.begin(
        tmp_path, scope="full", steps=steps, event="verify-push", env=env
    )
    rt_cfg.write_text('{"apiOrigin":"http://127.0.0.1:19123"}\n', encoding="utf-8")
    rec2 = obs2.finish(ok=True, duration_ms=1100)
    assert rec2 is not None
    assert rec2.verdict == "shadow_hit_confirmed"

    # Mutating an immutable JS asset mid-run STILL triggers mid_run_mutation.
    obs3 = shadow_receipt.ShadowObserver.begin(
        tmp_path, scope="full", steps=steps, event="verify-push", env=env
    )
    (dist / "assets/app.js").write_text("console.log(2);\n", encoding="utf-8")
    rec3 = obs3.finish(ok=True, duration_ms=1100)
    assert rec3 is not None
    assert rec3.verdict == "miss"
    assert rec3.miss_reason == "mid_run_mutation"

    # Symlinked ditto-runtime-config.json fails closed as unhashable_input.
    outside = tmp_path / "outside.json"
    outside.write_text("{}\n", encoding="utf-8")
    rt_cfg.unlink()
    rt_cfg.symlink_to(outside)
    obs4 = shadow_receipt.ShadowObserver.begin(
        tmp_path, scope="full", steps=steps, event="verify-push", env=env
    )
    rec4 = obs4.finish(ok=True, duration_ms=100)
    assert rec4 is not None
    assert rec4.miss_reason == "unhashable_input"
