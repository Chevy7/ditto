---
name: ditto-pit-safety
description: Use for Ditto data queries, rolling or shift operations, joins, factors, feature materialization, backtests, signals, knowledge dates, publication cutoffs, revisions, and source snapshots. Prevents look-ahead by requiring fail-closed visibility, explicit time semantics, snapshot propagation, and future-sentinel tests.
---

# Ditto PIT Safety

Assume data is unavailable until the code proves it was knowable at the decision time.

Read [references/pit-contract.md](references/pit-contract.md) before changing temporal query or computation logic.

The visibility rule is [ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md): a record is knowable from its own business time, the latest value of a record wins, and the workstation's receipt time does not gate historical visibility. It covers the nightly decision publications; [the contract's scope](references/pit-contract.md#scope) lists the readers that still select by receipt time.

## Define time before code

Record the decision timestamp and distinguish:

- business time: the record's own trade date, announcement date or effective date; it alone decides whether the fact was knowable at the decision;
- receipt time: when this workstation fetched or published the row; operational metadata for real-time decisions, not a historical visibility gate where ADR 0020 applies;
- bound publication: which retained release the read is pinned to; an identity for reproducibility. A market read whose cutoff predates the current release still binds the latest release built before the cutoff;
- execution time: when a signal can become an order or fill.

If any required dimension is absent or ambiguous, fail closed. Do not substitute wall-clock “now”. Among the records whose business time is visible, take the latest one; do not rebuild version chains or select by receipt time.

## Preserve causality

- Propagate `knowledge_date`, publication cutoff, and source snapshot across services, DTOs, caches, materialization, and replay.
- Use half-open version validity: `effective_from <= as_of < effective_to`, with null `effective_to` meaning open-ended.
- Use backward as-of joins on the knowledge field, partitioned by entity and sorted explicitly.
- Exclude the current decision row from historical features: a left-closed time window or an explicit `shift(1)` before point-count rolling.
- Keep T-day decisions from executing on unavailable T-day close information; model the next eligible execution time explicitly.
- Key caches and artifacts by all temporal visibility inputs.

## Prove absence of leakage

Use a future sentinel (a row, or a changed value for an existing record, whose business time is after the cutoff) that would change the result if leaked. Verify exclusion beyond the cutoff and inclusion at a nearby allowed instant through the affected query, computation or replay entry point. For unsafe behavior, first reproduce the failure.

Run the affected tests and the existing PIT suite (`task pit`). Cross-package boundaries also require `task arch-check`; broader verification follows [the testing guide](../../../docs/engineering/testing.md).

Report the decision time, knowledge cutoff, snapshot identity, window/join semantics and actual verification results.
