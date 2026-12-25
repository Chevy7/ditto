"""
Ditto portfolio & accounting capability package.

Deliberate dual-purpose internal boundary:
- ``ditto_portfolio.accounting`` (``Account``, ``CashBook``, ``Position``):
  mutable float/int in-memory simulation state tuned for ``< 20s`` Track 2
  event-driven and vectorized backtest throughput.
- ``ditto_portfolio.account_ledger``, ``account_projection``, ``account_returns``,
  and ``accounting.dividend_tax``: immutable Decimal append-only single-event
  ledger, 7-term equity conservation, and statutory FIFO holding-period dividend
  tax replay for ``Paper`` and ``Manual`` accounts (``Model`` remains a target
  weight snapshot and never writes ledger events).
"""

__all__: list[str] = []
