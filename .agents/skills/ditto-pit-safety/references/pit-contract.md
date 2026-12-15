# Ditto PIT contract

## Visibility model (`QueryClock`)

Every PIT read requires an explicit `QueryClock(as_of_date: date, phase: Literal["PRE_OPEN", "POST_CLOSE"])` with strict total order:

`PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`

Wall-clock `date.today()` is never substituted for business time; missing or malformed clocks fail closed.

All 18 Tier 1 Parquet lake families enforce their visibility boundary inside `LakeQueryService`:

- **A-share daily OHLC / adj_factor / limit / status / `daily_basic` / moneyflow / cyq_perf / limit_list / top_list_inst / industry_flow / ETF daily prices / CN & SW indices / CN bond curve / CFFEX futures basis**: visible at `POST_CLOSE(D)` (never at `PRE_OPEN(D)`).
- **Margin trading (`smart_pledge_margin` `margin`) & ETF shares (`etf_daily` share columns)**: visible only at `PRE_OPEN(next_trading_day(D))` (`POST_CLOSE(D)` is strictly masked).
- **ETF NAV (`etf_daily` NAV columns)**: domestic ETFs at `POST_CLOSE(D)`; cross-border QDII at `POST_CLOSE(D + nav_lag_days)` (default conservative `D+2`), preserving `nav_as_of_date` and `lagged_premium_rate`.
- **Financial statements & single-quarter/TTM (`equity_financial_raw`, `equity_financial_ttm`)**: single business-time anchor `POST_CLOSE(f_ann_date)` (non-trading disclosure day rolls to `PRE_OPEN(next_trading_day(f_ann_date))`; empty `f_ann_date` falls back to `ann_date`; both null drops row). Late incomplete revisions coalesce field-by-field (`coalesce(new, previous_non_null)`) and log erasure warnings to `dq_anomalies`.
- **Event disclosures (`equity_earnings_events`, `smart_share_float`, `smart_repurchase`, `smart_holder_number`, `smart_holder_trade`, `ref_dividend`, `etf_dividend`, pledge rows)**: `POST_CLOSE(ann_date)` (non-trading day rolls to `PRE_OPEN(next_trading_day(ann_date))`).
- **Index weights (`index_weights`)**: `PRE_OPEN(next_trading_day(obs_date))` forward-filled.
- **Industry membership (`ref_industry_member`)**: half-open `[effective_from, effective_to)`.
- **Global indices & US FRED daily market series**: `PRE_OPEN(first_cn_trading_day > U)`.
- **US FRED revised macro series (9 ALFRED vintage series)**: full revision history preserved with `realtime_start = R`, backward `join_asof` at `PRE_OPEN(first_cn_trading_day > R)`.
- **China macro (`macro_cn_macro`)**: explicit empirical lag from `period_end` (`PMI +1d`, `CPI/PPI +12d`, `M2/TSF +15d`, `GDP +20d`, `LPR/SHIBOR +0d`).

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

If `effective_to == 2026-01-15`, the version is not visible on that date. Boundary tests must cover the last included and first excluded instants.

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
