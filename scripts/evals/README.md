# Local Trajectory-Level Agent Eval Suite (`scripts/evals/`)

Lightweight, local-only regression suite of 6 real historical Ditto tasks (ADR 0022 / `local-186` T5.4).
**Policy**: Runs locally on demand; never enters blocking CI and requires no cloud eval service.

## Task Coverage

| Task ID | Domain Category | Associated Skill |
| --- | --- | --- |
| `eval-01-pit-future-leakage` | PIT post-close visibility & future-sentinel isolation | `ditto-pit-safety` |
| `eval-02-openapi-contract-increment` | Cross-stack OpenAPI snapshot & Web schema/type parity | `ditto-contract-pipeline` |
| `eval-03-manual-ledger-conservation` | `Manual` event-sourced ledger conservation & reversal | `ditto-data-lake-v2` |
| `eval-04-lake-l2-quarantine` | Data Lake v2 anomaly L2 quarantine isolation | `ditto-data-lake-v2` |
| `eval-05-tach-architecture-boundary` | Native `tach` cross-domain boundary & hygiene | `AGENTS.md` |
| `eval-06-scheduler-wakeup-catchup` | Embedded APScheduler 3.11 catch-up & holiday skip | `ditto-data-lake-v2` |

Each task pins a post-sealoff `base_commit` (`2f080f483`, compatible with the single-package `uv` + `Node 24 + pnpm 10` toolchain), records its `historical_fix_commit`, and applies a deterministic historical fault patch under `scripts/evals/patches/` inside an isolated temporary `git worktree` (with `sitecustomize.py` stripping `HEAD`'s editable `.pth` path to prevent source leakage, and all read-only test and `-m tooling.*` verifiers restored from `base_commit` prior to grading).

## Usage

List tasks:

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py --list
```

Run the isolated suite integrity audit (proves every task **fails** on its faulty baseline and **passes** on its gold state in isolated worktrees; reports `Pass@1: N/A` because no live model runs):

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --verify-baseline \
  --json-out docs/evidence/734-local-handoff/local-186-trajectory-eval-baseline.json \
  --md-out docs/evidence/734-local-handoff/local-186-trajectory-eval-baseline.md
```

Benchmark an external local Agent CLI against isolated temporary `git worktree` checkouts with each task's fault patch applied (reports live `Pass@1`, `Turns`, `Verify (s)`, and `Token Cost ($)`):

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --run-cmd 'my-agent --cwd {worktree} --prompt-file {prompt_file} --metrics-out {metrics_file}' \
  --json-out .cache/eval-run.json \
  --md-out .cache/eval-run.md
```

Optional `{metrics_file}` JSON schema produced by the agent wrapper: `{"turns": 4, "token_cost_usd": 0.12}`.
