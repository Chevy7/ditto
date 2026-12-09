# Ditto PIT contract

## Visibility model

At decision time `T`, a row is usable only if every required visibility condition is satisfied:

- its business time is no later than the declared cutoff: the trade date for adjustment factors and status, the day after the session for quotes and valuation, the day after the announcement for filings (statements and indicators), effective dates for identity and classification;
- where it carries an effective interval, that interval is effective at the requested as-of time;
- it belongs to the publication the read is bound to;
- required identity and time metadata are present.

Among the usable rows of one record, take the latest. The workstation's receipt time (`available_at`, `observed_at`, `published_at`) does not gate historical visibility; it only decides whether a row exists yet for a real-time decision ([ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md)).

## Scope

ADR 0020 is implemented for the nightly decision publications: quotes, adjustment factors, status, valuation, industry mapping, membership intervals, financial statements and financial indicators. One exception to "latest wins": a financial indicator row the provider flags as a correction outranks an unflagged row of the same disclosure, whatever the receipt order.

Other readers still select by receipt time until they are converted. Do not take them as examples of the rule: index weights, pledge ratios, ETF NAV, ETF listings, market context, the catalog roster lane, the research lane, and a market read whose cutoff predates the current release (`CanonicalMarket.bind` falls back to the release built before it). The live valuation reader refuses a price not yet received, which is the real-time use ADR 0020 keeps.

One deliberate exception for live evening reads: the workbench's live chart, its overlay series and the bars display reads bind the market with `released=True` and read a session once the bound release was built after it closed, so an evening chart shows that day's bar. The evening manual sizing reads the signal day's execution bar and native ETF limits from its bound release by the same rule (`released_daily_facts`), because the quantities it gives execute on the next session. A next session's risk-warning status is not a released fact: it is a separate knowledge-date read and must be declared by the signal day. The release only stands in for the provider's next-day stamp: a row stamped to be known later than the day after its session keeps the knowledge clock. Only the published chart path can turn the flag on for a chart: the chart facade clears a caller's `released` flag at entry and sets it again once a release is bound for a request without a chosen cutoff. Signals, backtests and research keep the knowledge-date clock above, `CanonicalMarket.get_bars` refuses a released market, and Paper execution still reads by knowledge date.

Missing cutoff or identity metadata is an error for PIT-sensitive paths. Ignoring the cutoff and falling back to whatever is latest is not safe.

## Version intervals

Use half-open intervals:

```python
visible = frame.filter(
    (pl.col("effective_from") <= as_of_date)
    & (
        pl.col("effective_to").is_null()
        | (pl.col("effective_to") > as_of_date)
    )
)
```

If `effective_to == 2026-01-15`, the version is not visible on that date. Boundary tests must cover the last included and first excluded instants.

## Knowledge time

Knowledge time is source-specific and must come from an explicit project contract. Typical interpretations include next-session availability for end-of-day bars, the day after the announcement for filings, and published effective time for index constituents. Do not invent `trade_date + 1` locally when an existing service owns that rule, and never derive it from when this workstation fetched the row.

## Historical windows

The value computed for decision row `T` must not consume row `T` when that observation is known only after the decision.

- Time-indexed DataFrame rolling: use a left-closed interval.
- Point-count Expr rolling: shift the series first, then roll.

```python
safe = pl.col("close").shift(1).rolling_mean(window_size=20).over("instrument_id")
```

Sort by entity and time before shift or rolling. Validate sparse calendars and group boundaries.

## As-of joins

Use a backward join from each decision to the latest record whose knowledge time is visible. Sort both inputs, partition by the complete entity key, and reject accidental forward/nearest strategies.

```python
result = decisions.join_asof(
    publications,
    left_on="decision_time",
    right_on="knowledge_time",
    by="instrument_id",
    strategy="backward",
)
```

The join output must retain or trace the selected record's source snapshot.

## Snapshot propagation

Publication and snapshot identity are part of the request and artifact identity. Include them in query DTOs, cache keys, materialization manifests, backtest inputs, lineage, and replay evidence. A cache keyed only by symbol/date can mix two publications inside one run. A source that changes a value replaces it in the next publication, so a comparison that must share data binds one publication.

## Execution timing

Separate signal generation from execution eligibility. If a signal uses T close, it cannot fill at that same close unless the data contract explicitly proves earlier availability and the execution model supports it.

## Future-sentinel test

Create a row, or a changed value for an existing record, whose business time is strictly after the cutoff, with an extreme value. Assert the result is identical with and without that future data. Then add a nearby row just inside the cutoff and assert it is consumed. This pair proves both exclusion and useful inclusion.

Mark the test `@pytest.mark.pit` and keep a focused regression test beside the owning package.
