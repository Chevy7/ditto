# Ditto PIT contract

## Visibility model (`QueryClock`)

Every PIT read requires an explicit `QueryClock(as_of_date: date, phase: Literal["PRE_OPEN", "POST_CLOSE"])` with strict total order:

`PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`

Wall-clock `date.today()` is never substituted for business time; missing or malformed clocks fail closed.

All asynchronous disclosure and cross-phase tables derive their non-null `available_date` via `ReferenceReaderPort.first_trading_day_strictly_after(day)` (strict `> day` via `bisect_right` on open sessions, fail-closed `LookupError` when calendar coverage is missing — never `ceil_to_trading_day + 1`, which drifts Friday vs Saturday announcements). Under Phase G5 (`local-221 G5B-1`), `ditto_features.panel` and `ditto_backtest` read exclusively through the narrow `AlignedLakeReader` protocol (`query_aligned`, right-clamped `query_active_events`, `query_bar_spine`) with explicit `EvaluationSpine(frame, decision_phase)` checked against `QueryClock` (`ClockBoundError` on any violation, `LakeAlignmentContractError` on contract or 1:1 parity violation; guarded by `ty` + `test_aligned_lake_reader_boundary_unit.py`), reserving `RawLakeReader.query` for Doctor, ops audit, and raw disclosure views.

See [packages/data/docs/data-manual.md](../../../../packages/data/docs/data-manual.md) for the complete Data Lake v2 table catalog, Tushare 15,000-credit endpoint rules, and two-phase PIT matrix.

All Tier 1 Parquet lake families enforce their visibility boundary inside `LakeQueryService` (aligned to live `20:15` Wave 2 availability so backtest visibility never precedes live availability):

- **A-share daily OHLC / adj_factor / limit / status / `daily_basic` / moneyflow / cyq_perf / limit_list / top_list_inst / industry_flow / ETF daily prices / CN & SW L1-L3 indices / CN bond curve / CFFEX futures basis**: visible at `POST_CLOSE(D)` (never at `PRE_OPEN(D)`).
- **Margin trading (`margin*`), ETF shares (`etf_daily` share columns), and weekly share pledge (`pledge_stat`)**: visible only at `PRE_OPEN(next_trading_day(D))` (`POST_CLOSE(D)` is strictly masked).
- **ETF NAV (`etf_daily` `unit_nav`/`accum_nav`/`nav_premium_rate`) & broad index valuation (`index_valuation`)**: domestic ETFs and `index_valuation` at `PRE_OPEN(next_trading_day(D))` (since official `fund_nav` updates after `20:30`, past `20:15` Wave 2); cross-border QDII at `PRE_OPEN(next_trading_day(max(ann_date, offset_trading_days(nav_as_of_date, nav_lag_days))))`, preserving `nav_as_of_date` and causal `lagged_premium_rate`.
- **Financial statements & single-quarter/TTM (`equity_financial_raw`, `equity_financial_ttm`)**: business-time anchor `eff_ann = coalesce(f_ann_date, ann_date)` visible at `PRE_OPEN(next_trading_day(eff_ann))` per [ADR 0020](../../../../docs/adr/0020-point-in-time-by-business-time-only.md). Late incomplete revisions coalesce field-by-field (`coalesce(new, previous_non_null)`) without filtering rows by `update_flag`.
- **Event disclosures (`equity_earnings_events`, `smart_share_float`, `smart_repurchase`, `smart_holder_number`, `smart_holder_trade`, `ref_dividend`, `etf_dividend`)**: visible at `PRE_OPEN(next_trading_day(ann_date))` (using `imp_ann_date` for implemented dividends).
- **Index weights (`index_weights`)**: `PRE_OPEN(next_trading_day(obs_date))` forward-filled.
- **Industry membership (`ref_industry_member`)**: half-open `[effective_from, effective_to)`.
- **Global indices, FX/commodities & ALL US FRED series (both revised ALFRED series and daily/weekly series using true ALFRED `realtime_start = R`)**: `PRE_OPEN(first_cn_trading_day > R)`, deduplicated to the latest visible `realtime_start` per `(indicator_code, obs_date)`.
- **China macro (`macro_cn_macro`)**: official `cn_schedule.publish_date` (`PRE_OPEN(next_trading_day(publish_date))`) when available, falling back to explicit empirical lag from `period_end` (`PMI +1d`, `CPI/PPI +12d`, `M1/M2/TSF +15d`, `GDP +20d`, `LPR/SHIBOR +0d`).

Local receipt timestamps (`available_at`, `observed_at`, `published_at`) never gate historical visibility ([ADR 0020](../../../../docs/adr/0020-point-in-time-by-business-time-only.md)), and the legacy `released=True` / `released_daily_facts` exception has been retired: live evening display simply queries `QueryClock.post_close(latest_business_date)`, while pre-open decisions query `QueryClock.pre_open(decision_date)`.

## Quarantine & fail-closed boundaries

- Rows flagged `adj_status == "SUSPECT_JUMP"` (unexplained non-dividend adjustment jumps) are excluded by default (`include_quarantined=False`) and disclosed on UI/risk-profile endpoints.
- Missing cutoff, missing calendar coverage, or invalid clock parameters fail closed rather than falling back to latest rows.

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

If `effective_to == 2026-01-15`, the version is not visible on that date. Boundary tests must cover the last included and first excluded instants. Under Phase G5 (`local-221`), `_intervals` lake tables project to the known effective axis `effective_from = max(raw_effective_from, available_date)` and seal open-ended segments with the non-null sentinel `date(9999, 12, 31)` so Parquet Min/Max Zone Maps apply without `COALESCE`, while stripping `effective_to` from aligned outputs to prevent right-boundary leakage.

## Historical windows

All expression rolling (`ts_mean`, `ts_std`, etc.) and lag (`ts_delay`, `ts_pct_change`) operators evaluate symmetrically over `[T - W + 1, T]` on input frames that `QueryClock` has already truncated to information available at decision time.

- For `PRE_OPEN(D)` decisions, `LakeQueryService` excludes bar `D`, so the final visible bar is `D - 1` and rolling/lag expressions naturally consume `[D - W, D - 1]` without hidden `.shift(1)` distortion.
- Sort by `(instrument_id, trade_date)` before rolling or shifting, and validate sparse calendars and group boundaries.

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

## Generation propagation

Include `(QueryClock, lake_generation_id)` in query cache keys, materialization manifests, backtest inputs, lineage, and replay evidence so distinct generations or clocks are never mixed.

## Execution timing

Separate signal generation (`PRE_OPEN(D)` or prior `POST_CLOSE(D-1)`) from execution fills on session `D`. A signal consuming session `D`'s close cannot fill at session `D`'s close.

## Future-sentinel test

Create a row, or a changed value for an existing record, whose business-time visibility slot is strictly after `clock`, with an extreme value. Assert the result is identical with and without that future data. Then add a nearby row just inside `clock` and assert it is consumed. Verify monotonicity `visible(PRE_OPEN(D)) <= visible(POST_CLOSE(D)) <= visible(PRE_OPEN(D+1))`.

Mark the test `@pytest.mark.pit` and keep a focused regression test beside the owning package.
