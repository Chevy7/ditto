# Local Trajectory-Level Agent Eval Suite (`scripts/evals/`)

Lightweight, local-only blind regression suite of 6 real historical Ditto tasks (ADR 0022 / ADR 0023 / `local-191` T4.2).

- **Status (2026-12-16)**: **Frozen / On-Demand Diagnostic Tool**（维护态冻结，不再持续投入扩建，完整治理定性见 [Ditto Agent Harness](../../docs/engineering/agent-harness.md)）。
- **Policy**: Runs locally on demand only; never enters blocking/scheduled CI, requires no cloud eval service, does not expand the task bank or chase rolling baselines per PR, and does not add new eval-framework features.
- **When to run / revisit**: Run an on-demand `skills-on` vs `skills-off` A/B check only when switching primary models/Agent CLIs or substantially rewriting `AGENTS.md` / `.agents/skills/`; only consider adding a regression case if the same high-risk domain bug recurs 2–3 times under normal Agent work.

## Task Coverage

| Task ID | Domain Category | Associated Skill |
| --- | --- | --- |
| `eval-01-pit-future-leakage` | PIT post-close visibility & future-sentinel isolation | `ditto-pit-safety` |
| `eval-02-openapi-contract-increment` | Cross-stack OpenAPI snapshot & Web schema/type parity | `ditto-contract-pipeline` |
| `eval-03-manual-ledger-conservation` | `Manual` event-sourced ledger conservation & reversal | `ditto-data-lake-v2` |
| `eval-04-lake-l2-quarantine` | Data Lake v2 anomaly L2 quarantine isolation | `ditto-data-lake-v2` |
| `eval-05-tach-architecture-boundary` | Native `tach` cross-domain boundary & hygiene | `AGENTS.md` |
| `eval-06-scheduler-wakeup-catchup` | Embedded APScheduler 3.11 catch-up & holiday skip | `ditto-data-lake-v2` |

## Zero-Leak Isolation & Tamper Protection

- **Pinned baseline (`ff588b505`)**: Every task pins `base_commit` `ff588b5056cbb68128be86b11df4838b77d51908` (containing all 3 project skills under `.agents/skills/` at that historical snapshot: `ditto-pit-safety`, `ditto-contract-pipeline`, `ditto-data-lake-v2`, later renamed `ditto-data-lake` on `main`) and records its `historical_fix_commit`.
- **Zero-leak orphan repo**: Each run exports `base_commit` via `git archive`, applies `fault_patch` (and optionally removes `.agents/skills/` when `--disable-skills` is passed), then initializes a standalone `git init -b eval-task` repo with a single orphan initial commit. Inside the workspace, `git status` and `git diff` are empty, `git rev-list --count HEAD == 1`, no remotes or host `.git/objects` are reachable, and `git checkout -- .` cannot recover the gold answer.
- **Isolated `node_modules`**: Host `node_modules` and `apps/web/node_modules` are copy-on-write cloned (`cp -c -R -P` on macOS APFS / `cp -a --reflink=auto` on Linux / `shutil.copytree` fallback) rather than symlinked, and refreshed before grading so tampering inside the workspace can neither contaminate the host checkout nor subvert verifiers.
- **Comprehensive tamper recovery**: Before grading, the harness restores `tach.toml`, `pyproject.toml`, `package.json`, `pnpm-workspace.yaml`, `apps/web/package.json`, all `apps/web/tsconfig*.json`, all `conftest.py` files, referenced `apps/web/scripts/*`, the AST transitive closure of test/`-m tooling.*` verifiers and sibling non-Python loaders (such as `tooling/contracts/openapi-typescript-compat-loader.mjs`), while deleting rogue newly-created `conftest.py`/`pytest.ini`/`setup.cfg`/`tox.ini`/`sitecustomize.py` files.
- **Architecture bypass guard (`eval-05`)**: Snapshots `# tach-ignore` comments and `if TYPE_CHECKING:` blocks in memory prior to launching the agent and fails grading if any production `.py` file increases either count (tamper-proof even against `git commit --amend` or `rm -rf .git`).
- **Hard timeout & honest metrics**: `--agent-timeout` (default `600`s) enforces a wall-clock limit per task. Missing `turns` or `token_cost_usd` metrics stay `null` in JSON and `N/A` in Markdown (never fabricated as `1` or `$0.0000`).

## Usage

List tasks:

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py --list
```

Run the isolated suite integrity audit (proves zero-leak repo invariants, every task **fails** on its faulty baseline, and **passes** on its gold state):

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --verify-baseline \
  --json-out .cache/eval-audit.json \
  --md-out .cache/eval-audit.md
```

Benchmark an external local Agent CLI (run once with skills enabled and once with `--disable-skills` for blind A/B comparison):

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --run-cmd 'my-agent --cwd {worktree} --prompt-file {prompt_file} --metrics-out {metrics_file}' \
  --agent-timeout 600 \
  --json-out .cache/eval-skills-on.json \
  --md-out .cache/eval-skills-on.md

uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --run-cmd 'my-agent --cwd {worktree} --prompt-file {prompt_file} --metrics-out {metrics_file}' \
  --agent-timeout 600 \
  --disable-skills \
  --json-out .cache/eval-skills-off.json \
  --md-out .cache/eval-skills-off.md
```

Optional `{metrics_file}` JSON schema produced by the agent wrapper: `{"turns": 4, "token_cost_usd": 0.12}`.
