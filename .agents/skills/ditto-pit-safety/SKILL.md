---
name: ditto-pit-safety
description: Use for Ditto data queries, rolling or shift operations, joins, factors, feature materialization, backtests, signals, knowledge dates, publication cutoffs, revisions, and source snapshots. Prevents look-ahead by requiring fail-closed visibility, explicit time semantics, snapshot propagation, and future-sentinel tests.
---

# Ditto PIT Safety

Assume data is unavailable until the code proves it was knowable at the decision time.

Read [references/pit-contract.md](references/pit-contract.md) before changing temporal query or computation logic.

The visibility rule is [ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md): a record is knowable from its own business time, the latest value of a record wins, and the workstation's receipt time never gates historical visibility. Every PIT read passes an explicit `QueryClock(as_of_date, phase)` — see [the visibility model](references/pit-contract.md#visibility-model-queryclock); the legacy `released_daily_facts` receipt-time exception has been retired.

## Define time before code

Record the decision clock and distinguish:

- business time: the record's own trade date, announcement date, or effective date; it alone decides whether the fact was knowable at `QueryClock(as_of_date, phase)`;
- receipt time: when this workstation fetched or wrote the row (`available_at`, `observed_at`, `published_at`); operational metadata only, never a historical visibility gate;
- lake generation (`lake_generation_id`): the snapshot identity paired with `QueryClock` for reproducible reads, caches, materialization, and replay;
- execution time: when a signal can become an order or fill.

If any required dimension is absent or ambiguous, fail closed. Do not substitute wall-clock `date.today()` / "now". Among records visible at `QueryClock`, take the latest business-time value; do not rebuild version chains or gate historical visibility by receipt time.

## Preserve causality

- Propagate `(QueryClock, lake_generation_id)` (plus any knowledge cutoff and source snapshot identity) across services, DTOs, caches, materialization, and replay.
- Use half-open version validity: `effective_from <= as_of_date < effective_to`, with null `effective_to` meaning open-ended.
- Use backward as-of joins on the knowledge field, partitioned by entity and sorted explicitly.
- Evaluate rolling/lag expressions symmetrically over `[T - W + 1, T]` on frames already truncated by `QueryClock` (for `PRE_OPEN(D)`, `LakeQueryService` excludes bar `D`, so rolling naturally consumes `[D - W, D - 1]` without hidden `.shift(1)` distortion — never double-shift).
- Keep T-day decisions from executing on unavailable T-day close information; model the next eligible execution time explicitly.
- Key caches and artifacts by all temporal visibility inputs (`QueryClock` and `lake_generation_id`).

## Prove absence of leakage

Use a future sentinel (a row, or a changed value for an existing record, whose business-time visibility slot is strictly after `QueryClock`) that would change the result if leaked. Verify exclusion beyond the clock, inclusion at a nearby allowed instant, and monotonicity `visible(PRE_OPEN(D)) <= visible(POST_CLOSE(D)) <= visible(PRE_OPEN(D+1))` through the affected query, computation, or replay entry point. For unsafe behavior, first reproduce the failure.

Run the affected tests and the existing PIT suite (`task pit`). Cross-package boundaries also require `task arch-check`; broader verification follows [the testing guide](../../../docs/engineering/testing.md).

Report the decision clock, knowledge cutoff, generation/snapshot identity, window/join semantics, and actual verification results.
