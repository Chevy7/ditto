# Local Trajectory-Level Agent Eval Suite (`scripts/evals/`)

Lightweight, local-only regression suite of 6 real historical Ditto tasks (ADR 0022 / `local-186` T5.4).
**Policy**: Runs locally on demand; never enters blocking CI and requires no cloud eval service.

## Task Coverage

| Task ID | Domain Category | Associated Skill |
| --- | --- | --- |
| `eval-01-pit-future-leakage` | PIT factor engine, TTM & future-sentinel isolation | `ditto-pit-safety` |
| `eval-02-openapi-contract-increment` | Cross-stack OpenAPI snapshot & Web schema parity | `ditto-contract-pipeline` |
| `eval-03-manual-ledger-conservation` | `Manual` event-sourced ledger conservation & reversal | `ditto-data-lake-v2` |
| `eval-04-lake-l2-quarantine` | Data Lake v2 anomaly L2 quarantine isolation | `ditto-data-lake-v2` |
| `eval-05-tach-architecture-boundary` | Native `tach` cross-domain boundary & hygiene | `AGENTS.md` |
| `eval-06-scheduler-wakeup-catchup` | Embedded APScheduler 3.11 catch-up & core backup | `ditto-data-lake-v2` |

## Usage

List tasks:

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py --list
```

Verify git commit provenance and run every task's real read-only verifier on `HEAD`, archiving baseline Markdown + JSON reports:

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --verify-baseline \
  --json-out docs/evidence/734-local-handoff/local-186-trajectory-eval-baseline.json \
  --md-out docs/evidence/734-local-handoff/local-186-trajectory-eval-baseline.md
```

Run an external local Agent CLI against isolated temporary `git worktree` checkouts at each task's `base_commit`:

```bash
uv run --no-sync python scripts/evals/agent_trajectory_eval.py \
  --run-cmd 'my-agent --cwd {worktree} --prompt-file {prompt_file} --metrics-out {metrics_file}' \
  --json-out .cache/eval-run.json \
  --md-out .cache/eval-run.md
```

Optional `{metrics_file}` JSON schema produced by the agent wrapper: `{"turns": 4, "token_cost_usd": 0.12}`.
