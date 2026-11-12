"""Backfill retained etf_dividend coverage for the frozen broad-index ETF pool.

Drives the production per-instrument ingestion path (the same
``CLIExecutor.ingest_by_instrument`` the CLI commands use) for dataset
``etf_dividend`` over each frozen pool member's full declared history, so the
2014 decade runs can freeze cash-dividend coverage fail-closed instead of
blocking on a missing dataset. Usage::

    DITTO_CONFIG_ROOT=... DITTO_STATE_ROOT=... uv run --no-sync python \\
        scripts/evidence/research_2014_etf_dividend_backfill.py \\
        --selection docs/evidence/research-2014-766-768/etf-pool-selection.json
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

import orjson
from ditto_apps.cli.context import create_executor


def main(argv: list[str] | None = None) -> int:
    """Ingest etf_dividend per frozen member; report per-instrument outcomes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--end", default=date.today().isoformat())
    parser.add_argument(
        "--start",
        default=None,
        help=(
            "统一请求起点, 格式 YYYY-MM-DD。缺省=各成员上市日。历史冻结的分红"
            "覆盖网格以全池最早上市日为界逐格校验; 晚上市成员自上市日起的"
            "请求窗口会在上市前留空格, 须以早于全池最早上市日的统一起点"
            "向源请求完整申报史。"
        ),
    )
    args = parser.parse_args(argv)
    selection = orjson.loads(args.selection.read_bytes())
    members = selection["members"]
    outcomes = []
    with create_executor() as executor:
        for member in members:
            ticker = member["ticker"]
            result = executor.ingest_by_instrument(
                "etf_dividend",
                ticker=ticker,
                start_date=args.start or member["list_date"],
                end_date=args.end,
            )
            outcomes.append(
                {
                    "ticker": ticker,
                    "status": result.get("status"),
                    "rows": result.get("row_count"),
                    "message": result.get("message"),
                }
            )
            sys.stderr.write(
                f"{ticker}: {result.get('status')} rows={result.get('row_count')}\n"
            )
    sys.stdout.write(
        orjson.dumps({"dataset": "etf_dividend", "outcomes": outcomes}).decode() + "\n"
    )
    failed = [row for row in outcomes if row["status"] not in {"success", "skipped"}]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
