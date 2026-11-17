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
import hashlib
import sys
from datetime import date, timedelta
from pathlib import Path

import orjson
from ditto_application.processes.ingestion.historical_members import (
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_apps.cli.context import create_executor
from ditto_apps.cli.executor import CLIExecutor
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.metadata_service import MetadataService

# Deterministic per-member window anchor. Assignment is index-based over the
# sorted roster, so every member (empty payload included) gets a unique
# snapshot identity while its window still starts before the pool's earliest
# listing date. shortcut: supports pools up to epoch..coverage_start days,
# ~7,600 members for the 1990 bound; widen the epoch if the pool outgrows it.
# Epoch 自 1970-01-02 起：1970-01-01 的空窗身份已被冒烟运行占用（空载荷
# 校验和恒同，快照身份无 ticker 维度），index 0 若为空载荷成员会撞
# immutable snapshot conflict（correctness F3）。
_UNIQUE_WINDOW_EPOCH = date(1970, 1, 2)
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


def _check_roster_fingerprint(
    journal: Path, members: list[dict[str, object]], *, subset: bool
) -> None:
    """Abort resume when the roster or epoch drifted between runs.

    index→start 映射只在同一 roster+epoch 下确定；漂移会让另一成员复用
    已烧毁的空窗身份（快照身份无 ticker 维度、空载荷校验和恒同），
    deterministic 撞 immutable snapshot conflict（correctness F3）。
    --only 冒烟子集不写不校验指纹（冒烟 journal 本就独立）。
    """
    if subset:
        return
    fingerprint = hashlib.sha256(
        orjson.dumps(
            {
                "epoch": _UNIQUE_WINDOW_EPOCH.isoformat(),
                "members": [
                    [str(m["ticker"]), int(m["instrument_id"]), str(m["list_date"])]
                    for m in members
                ],
            }
        )
    ).hexdigest()
    marker = journal.with_suffix(journal.suffix + ".fingerprint")
    if marker.exists():
        recorded = marker.read_text().strip()
        if recorded != fingerprint:
            raise SystemExit(
                "roster/epoch fingerprint drifted since first run; "
                "use a fresh --journal to avoid snapshot identity reuse"
            )
    else:
        marker.write_text(fingerprint + "\n")


def _journal_done(journal: Path, request_end: str) -> set[str]:
    """Done = success/skipped AND recorded window end matches this request end.

    请求终点漂移（跨天重跑）后旧窗不覆盖新终点，须同轮补拉而非跳过
    （correctness F4；_verify_coverage 的方向性要求 request_end 覆盖）。
    """
    if not journal.exists():
        return set()
    done: set[str] = set()
    for line in journal.read_text().splitlines():
        if not line.strip():
            continue
        record = orjson.loads(line)
        if record.get("status") in _DONE_STATUSES and record.get("end") == request_end:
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
        try:
            tickers = snapshot.source_ticker_scope
        except ValueError:
            # 存量快照 partition/metadata scope 不一致（correctness F5）：
            # 计为不可覆盖，不让自检崩溃成 traceback。
            continue
        for ticker in tickers:
            by_ticker.setdefault(ticker, []).append(
                (snapshot.request_start, snapshot.request_end)
            )
    gaps = []
    for member in members:
        windows = by_ticker.get(str(member["ticker"]), [])
        if not any(w[0] <= coverage_start and w[1] >= request_end for w in windows):
            gaps.append(str(member["ticker"]))
    return gaps


def _ingest_with_empty_recheck(
    executor: CLIExecutor,
    member: dict[str, object],
    start: str,
    request_end: str,
) -> dict[str, object]:
    """Ingest one member; a first-attempt empty is re-requested once.

    代理后端池失步可对有分红标的返回 code=0 空体（#658 常态故障类）；
    空载荷一旦留存即成为可消费的「从未分红」证据并被 newest-wins 血统
    永久遮蔽真实分红（correctness F1）。同窗重调一次：真空态幂等无痕，
    瞬时空在同窗产生更晚的非空快照并赢得血统，自愈。
    """
    result = executor.ingest_by_instrument(
        "dividend",
        instrument_id=int(member["instrument_id"]),
        start_date=start,
        end_date=request_end,
    )
    if result.get("status") != "success" or result.get("row_count"):
        return result
    second = executor.ingest_by_instrument(
        "dividend",
        instrument_id=int(member["instrument_id"]),
        start_date=start,
        end_date=request_end,
    )
    outcome = dict(second)
    if second.get("row_count"):
        outcome["message"] = (
            f"first attempt returned empty; retry rows={second.get('row_count')}"
        )
        outcome["empty_first_attempt"] = True
    else:
        outcome["verified_empty"] = True
    return outcome


def _recheck_journal_empties(
    journal: Path,
    executor: CLIExecutor,
) -> list[dict[str, object]]:
    """Re-request journal rows==0 successes with their recorded windows.

    首轮运行由旧代码（无同窗复核）完成时，rows==0 成功会因 done 跳过
    复核。按 journal 记录的原窗（含记录端点，非环境端点）重调：真空
    幂等无痕；瞬态空产生更晚的同窗非空快照赢得血统。同窗=同身份走
    修订路径，不产生新身份（correctness 复审 R1：按环境端点过滤会让
    隔天后置复核静默零候选绿灯）。
    """
    if not journal.exists():
        return []
    empty_members: dict[str, dict[str, object]] = {}
    for line in journal.read_text().splitlines():
        if not line.strip():
            continue
        record = orjson.loads(line)
        ticker = str(record.get("ticker"))
        if record.get("recheck_of_empty"):
            empty_members.pop(ticker, None)
            continue
        if (
            record.get("status") == "success"
            and record.get("rows") == 0
            and ticker not in empty_members
        ):
            empty_members[ticker] = record
    outcomes: list[dict[str, object]] = []
    with journal.open("a", encoding="utf-8") as stream:
        for ticker, record in sorted(empty_members.items()):
            result = _ingest_with_empty_recheck(
                executor,
                {
                    "ticker": ticker,
                    "instrument_id": int(record["instrument_id"]),
                },
                str(record["start"]),
                str(record["end"]),
            )
            entry = {
                "ticker": ticker,
                "instrument_id": int(record["instrument_id"]),
                "start": str(record["start"]),
                "end": str(record["end"]),
                "status": str(result.get("status")),
                "rows": result.get("row_count"),
                "message": result.get("message"),
                "recheck_of_empty": True,
            }
            if result.get("verified_empty"):
                entry["verified_empty"] = True
            if result.get("empty_first_attempt"):
                entry["empty_first_attempt"] = True
            stream.write(orjson.dumps(entry).decode() + "\n")
            stream.flush()
            outcomes.append(entry)
            sys.stderr.write(
                f"[recheck] {ticker}: {entry['status']} rows={entry['rows']}\n"
            )
    return outcomes


def _journal_recorded_starts(journal: Path) -> dict[str, str]:
    """Last recorded window start per ticker (any status).

    跨 epoch 断点续跑时，已尝试成员（含失败重试）沿用其记录窗：同窗=
    同身份走修订路径；新窗重映射会让重试成员复用邻位已提交空窗身份
    （快照身份无 ticker 维度）→immutable conflict（correctness 复审 R2）。
    顺序处理下未触达成员是连续尾部，新 epoch 起点不与已提交窗相邻。
    """
    if not journal.exists():
        return {}
    starts: dict[str, str] = {}
    for line in journal.read_text().splitlines():
        if not line.strip():
            continue
        record = orjson.loads(line)
        if record.get("start") and record.get("ticker"):
            starts[str(record["ticker"])] = str(record["start"])
    return starts


def _run_recheck_mode(journal: Path) -> int:
    """--recheck-empty mode: verify journal empty successes, report, exit."""
    journal.parent.mkdir(parents=True, exist_ok=True)
    with create_executor() as executor:
        rechecks = _recheck_journal_empties(journal, executor)
    healed = [e for e in rechecks if e.get("rows")]
    recheck_failed = [e for e in rechecks if e["status"] not in _DONE_STATUSES]
    sys.stderr.write(
        f"recheck empties={len(rechecks)} healed={len(healed)} "
        f"failed={len(recheck_failed)}\n"
    )
    return 1 if recheck_failed else 0


def _filter_members(
    members: list[dict[str, object]], args: argparse.Namespace
) -> list[dict[str, object]]:
    """Apply --only / --limit to the resolved roster."""
    if args.only:
        wanted = {item.strip() for item in args.only.split(",")}
        missing = wanted - {str(m["ticker"]) for m in members}
        if missing:
            raise SystemExit(f"--only tickers not in roster: {sorted(missing)}")
        members = [m for m in members if str(m["ticker"]) in wanted]
    if args.limit:
        members = members[: args.limit]
    return members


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
    parser.add_argument(
        "--recheck-empty",
        action="store_true",
        help="only re-request journal rows==0 successes with their recorded "
        "windows (post-pass for runs started before the empty-recheck fix)",
    )
    args = parser.parse_args(argv)

    if args.recheck_empty:
        return _run_recheck_mode(args.journal)

    members = _filter_members(
        _roster_members(args.universe, args.start, args.end), args
    )
    coverage_start = min(str(m["list_date"]) for m in members)
    last_start = _unique_start(len(members) - 1)
    if not last_start < coverage_start:
        raise SystemExit(
            "unique-window epoch exhausted: "
            f"{last_start} >= coverage bound {coverage_start}"
        )

    args.journal.parent.mkdir(parents=True, exist_ok=True)
    _check_roster_fingerprint(args.journal, members, subset=bool(args.only))
    done = _journal_done(args.journal, args.request_end)
    recorded_starts = _journal_recorded_starts(args.journal)
    counts: dict[str, int] = {}
    verified_empty: list[dict[str, object]] = []
    with args.journal.open("a", encoding="utf-8") as journal:
        with create_executor() as executor:
            for index, member in enumerate(members):
                ticker = str(member["ticker"])
                if ticker in done:
                    continue
                # 已尝试成员沿用 journal 记录窗（同窗=同身份，修订路径）；
                # 只有未触达成员才分配新 epoch 窗（R2）。
                start = recorded_starts.get(ticker) or _unique_start(index)
                result = _ingest_with_empty_recheck(
                    executor, member, start, args.request_end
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
                if result.get("verified_empty") or result.get("empty_first_attempt"):
                    record["verified_empty"] = bool(result.get("verified_empty"))
                    record["empty_first_attempt"] = bool(
                        result.get("empty_first_attempt")
                    )
                    if result.get("verified_empty"):
                        verified_empty.append(member)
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
        "verified_empty_members": len(verified_empty),
        # 老上市却「从未分红」极罕见——真空调上双确认后仍须人工复核名单。
        "suspicious_old_empties": [
            str(m["ticker"])
            for m in verified_empty
            if str(m["list_date"]) < "2015-01-01"
        ],
    }
    sys.stdout.write(orjson.dumps(summary, option=orjson.OPT_INDENT_2).decode() + "\n")
    failed = sum(
        count for status, count in counts.items() if status not in _DONE_STATUSES
    )
    return 1 if failed or gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
