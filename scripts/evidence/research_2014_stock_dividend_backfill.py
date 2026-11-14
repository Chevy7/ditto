"""Backfill retained dividend coverage for the frozen csi_a_share stock pool.

Drives the production per-instrument ingestion path (the same
``CLIExecutor.ingest_by_instrument`` the CLI commands use) for dataset
``dividend`` over each roster member's full declared history, so the #766
decade run can freeze dividend coverage fail-closed instead of blocking on
retained-evidence gaps (票 local-013). Roster membership is resolved exactly
the way the freeze lane does (``freeze_membership_intervals`` +
``freeze_roster``), and every member is requested over a per-member unique
window that covers the pool's earliest listing date: identical empty payloads
under identical windows collapse into one snapshot identity (identity has no
ticker dimension), which would leave zero-dividend members without consumable
coverage evidence. Usage::

    DITTO_CONFIG_ROOT=... DITTO_STATE_ROOT=... DITTO_CACHE_ROOT=... \\
        uv run --no-sync python \\
        scripts/evidence/research_2014_stock_dividend_backfill.py \\
        --journal .cache/stock-dividend-backfill/journal.jsonl
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import orjson
from ditto_application.builders.historical_members import (
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_apps.cli.context import create_executor
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.metadata_service import MetadataService

# Deterministic per-member window anchor. Assignment is index-based over the
# sorted roster, so every member (empty payload included) gets a unique
# snapshot identity while its window still starts before the pool's earliest
# listing date. shortcut: supports pools up to epoch..coverage_start days,
# ~7,600 members for the 1990 bound; widen the epoch if the pool outgrows it.
_UNIQUE_WINDOW_EPOCH = date(1970, 1, 1)
_DONE_STATUSES = frozenset({"success", "skipped"})


def _roster_members(universe: str, start: str, end: str) -> list[dict[str, object]]:
    """Resolve the exact roster the freeze lane gates (benchmark parity)."""
    with make_app_container() as container:
        metadata = container.get(MetadataService)
        assert isinstance(metadata, MetadataService)
        intervals = freeze_membership_intervals(
            metadata, universe, start=start, end=end
        )
        roster = list(freeze_roster(metadata, intervals, start=start, source="tushare"))
    members: dict[str, dict[str, object]] = {}
    for row in roster:
        ticker = str(row["source_ticker"])
        entry = {
            "ticker": ticker,
            "instrument_id": int(str(row["instrument_id"])),
            "list_date": str(row["list_date"]),
        }
        if ticker in members and members[ticker] != entry:
            raise SystemExit(f"roster has inconsistent rows for {ticker}")
        members[ticker] = entry
    return [members[ticker] for ticker in sorted(members)]


def _unique_start(index: int) -> str:
    """Per-member unique window start, all before the pool's coverage bound."""
    return (_UNIQUE_WINDOW_EPOCH + timedelta(days=index)).isoformat()


def _journal_done(journal: Path) -> set[str]:
    if not journal.exists():
        return set()
    done: set[str] = set()
    for line in journal.read_text().splitlines():
        if not line.strip():
            continue
        record = orjson.loads(line)
        if record.get("status") in _DONE_STATUSES:
            done.add(str(record["ticker"]))
    return done


def _verify_coverage(
    members: list[dict[str, object]],
    coverage_start: str,
    request_end: str,
) -> list[str]:
    """Replicate the freeze gate: retained, ticker-scoped, window-covering."""
    with make_app_container() as container:
        reader = container.get(SnapshotReadService)
        assert isinstance(reader, SnapshotReadService)
        snapshots = reader.list_snapshots(dataset_id="dividend", source="tushare")
    by_ticker: dict[str, list[tuple[str, str]]] = {}
    for snapshot in snapshots:
        if not snapshot.payload_retained:
            continue
        for ticker in snapshot.source_ticker_scope:
            by_ticker.setdefault(ticker, []).append(
                (snapshot.request_start, snapshot.request_end)
            )
    gaps = []
    for member in members:
        windows = by_ticker.get(str(member["ticker"]), [])
        if not any(w[0] <= coverage_start and w[1] >= request_end for w in windows):
            gaps.append(str(member["ticker"]))
    return gaps


def main(argv: list[str] | None = None) -> int:
    """Ingest dividend per roster member; verify freeze-gate coverage after."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe", default="csi_a_share")
    parser.add_argument("--start", default="2014-01-01", help="run window start")
    parser.add_argument(
        "--end", default="2026-11-11", help="run window end (freeze bound)"
    )
    parser.add_argument("--request-end", default=date.today().isoformat())
    parser.add_argument(
        "--journal",
        type=Path,
        default=Path(".cache/stock-dividend-backfill/journal.jsonl"),
        help="append-only per-member outcome log; done members are skipped on rerun",
    )
    parser.add_argument(
        "--only",
        default=None,
        help="comma-separated source tickers; smoke-test subset of the roster",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="first N roster members"
    )
    args = parser.parse_args(argv)

    members = _roster_members(args.universe, args.start, args.end)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",")}
        missing = wanted - {str(m["ticker"]) for m in members}
        if missing:
            raise SystemExit(f"--only tickers not in roster: {sorted(missing)}")
        members = [m for m in members if str(m["ticker"]) in wanted]
    if args.limit:
        members = members[: args.limit]
    coverage_start = min(str(m["list_date"]) for m in members)
    last_start = _unique_start(len(members) - 1)
    if not last_start < coverage_start:
        raise SystemExit(
            "unique-window epoch exhausted: "
            f"{last_start} >= coverage bound {coverage_start}"
        )

    args.journal.parent.mkdir(parents=True, exist_ok=True)
    done = _journal_done(args.journal)
    counts: dict[str, int] = {}
    with args.journal.open("a", encoding="utf-8") as journal:
        with create_executor() as executor:
            for index, member in enumerate(members):
                ticker = str(member["ticker"])
                if ticker in done:
                    continue
                start = _unique_start(index)
                result = executor.ingest_by_instrument(
                    "dividend",
                    instrument_id=int(member["instrument_id"]),
                    start_date=start,
                    end_date=args.request_end,
                )
                status = str(result.get("status"))
                record = {
                    "ticker": ticker,
                    "instrument_id": int(member["instrument_id"]),
                    "start": start,
                    "end": args.request_end,
                    "status": status,
                    "rows": result.get("row_count"),
                    "message": result.get("message"),
                }
                journal.write(orjson.dumps(record).decode() + "\n")
                journal.flush()
                counts[status] = counts.get(status, 0) + 1
                sys.stderr.write(
                    f"[{index + 1}/{len(members)}] {ticker}: {status} "
                    f"rows={result.get('row_count')}\n"
                )

    gaps = _verify_coverage(members, coverage_start, args.request_end)
    summary = {
        "dataset": "dividend",
        "ticket": "local-013",
        "universe": args.universe,
        "members": len(members),
        "already_done": len(done & {str(m["ticker"]) for m in members}),
        "coverage_start": coverage_start,
        "request_end": args.request_end,
        "counts": counts,
        "coverage_gaps": gaps[:20],
        "coverage_gap_count": len(gaps),
    }
    sys.stdout.write(orjson.dumps(summary, option=orjson.OPT_INDENT_2).decode() + "\n")
    failed = sum(
        count for status, count in counts.items() if status not in _DONE_STATUSES
    )
    return 1 if failed or gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
