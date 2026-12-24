# 3-Account Single Event-Sourced Ledger Invariants

See [CONTEXT.md](../../../../CONTEXT.md) for product-level definitions of the three accounts and `1R` risk framing.

## Strict 3-account separation

Keep the three accounts strictly isolated in identity, mutation rules, and valuation provenance (`(QueryClock, lake_generation_id)`):

- **`Model`**: Read-only target portfolio derived from the active `StrategySpec`; never accepts manual cash/trade edits.
- **`Paper`**: Strategy-bound deterministic simulated execution (`auto_follow` or explicit paper session fills) evaluated exclusively on unadjusted raw prices (`Raw`) plus explicit corporate-action events and `InstrumentMicrostructure` lot rounding.
- **`Manual`**: Real-world personal holdings recorded via user trade entries or broker statement imports (`ditto_execution.statements`); never connects to live broker order routing.

## Append-only `ledger_event` replay & dual anchors

- All `Manual` and `Paper` cash balances, `PositionLot` FIFO tax/cost lots, and realized/unrealized PnL derive exclusively from replaying immutable `ledger_event` rows in `workstation.sqlite` (`ledger_account` + `ledger_event`).
- **Never `UPDATE` or `DELETE` committed `ledger_event` rows**: model corrections, cancellations, and reversals strictly as new append-only events referencing the target event ID, using the endpoint’s actual idempotency contract. Check a repeated request and an interrupted write through the public endpoint.
- Every instrument-bearing ledger/plan row persists immutable `(instrument_id, ticker)` dual anchors (`instrument_id: int` + canonical `ticker: str` such as `"600519.SH"`) and fixed-point `Decimal` (`TEXT`) monetary amounts—never binary `float`/`REAL`.

## Conservation, external cash flows & `1R` denominator

- **Cash & lot conservation**: Cash balance must remain non-negative across every valid replay prefix; lot transfers (splits, bonus shares, rights, CB conversions) preserve cost basis according to the action’s accounting rules. Verify the applicable NAV conservation equations in [portfolio accounting](../../../../packages/portfolio/src/ditto_portfolio/accounting/).
- **Performance-neutral external flows**: Deposits and withdrawals adjust account equity/cash without polluting time-weighted return or strategy alpha attribution.
- **`1R` denominator discipline**: Compute R-multiples (`mae_r`, `mfe_r`, `realized_r`) strictly over trades where `risk_1r > 0`; never blend unsized trades (`risk_1r == 0` or `NULL`) into the denominator.
