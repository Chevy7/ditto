"""
大字段证据的文件化与校验读取（票 local-034）.

SQLite 单字符串上限 ~1GiB：全市场池的 ``participation``（成员×交易日）内联
metadata 会溢出并吞掉主流程结果。本模块把大字段落成 state root 下文件产物
（小行集 JSON、帧 parquet），metadata 只留紧凑摘要（行数 + 文件身份 =
文件名 + sha256）。一律文件化，无大小阈值分支；存量内联形态的 artifact
由读取侧兼容（无 ``evidence_files`` 键即走内联）。文件与 state root 同寿
（证据保留语义），artifact 归档不删文件。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import polars as pl
from ditto_platform.foundation import (
    atomic_bytes_write,
    atomic_write,
    json_dumps_bytes,
    json_loads,
)
from ditto_platform.foundation.util.io import sha256_file

from ditto_strategy.errors import StrategyError
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.models import StrategyRunRecord

_ROSTER_FILE = "roster.json"
_INTERVALS_FILE = "membership_intervals.json"
_MAX_PARTICIPATION_PAGE = 500
_PARTICIPATION_FILE = "participation.parquet"
# HISTORICAL_INPUTS 的 scope 读取面只有两字段；participation 无 metadata
# 消费者（DAILY_PARTICIPATION 走专用 loader），仅留文件身份。
_SCOPE_FIELDS = ("membership_intervals", "roster")


@dataclass(frozen=True)
class ArtifactFileLayout:
    """
    大体量证据文件布局（state root 下 per-run 持久目录）.

    显式定位（对齐 FreezeScratchLayout 先例）：由部署层从 state root 派生
    注入；与 scratch 不同，本目录不随 run 结束回收。
    """

    root: Path

    def artifact_dir(self, run_id: str, artifact: str) -> Path:
        """Per-artifact 证据目录；run_id 身份隔离并发运行."""
        return self.root / run_id / artifact

    def report_dir(self, run_id: str) -> Path:
        """The managed ordinary report directory."""
        if Path(run_id).name != run_id or run_id in {"", ".", ".."}:
            raise ValueError("invalid backtest report run identity")
        directory = self.root / "backtest-reports" / run_id
        if not directory.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("managed report directory escapes the artifact root")
        return directory

    def resolve(self, record: StrategyArtifactRecord) -> StrategyArtifactRecord | None:
        """Resolve a managed identity under this workstation's state root."""
        kind = record.artifact_type
        if not record.file_path or kind not in (
            ArtifactKind.BACKTEST_REPORT,
            ArtifactKind.HISTORICAL_INPUTS,
            ArtifactKind.DAILY_PARTICIPATION,
        ):
            return record
        run_id = record.run_id
        if Path(run_id).name != run_id or run_id in {"", ".", ".."}:
            return None
        relative = (
            Path("backtest-reports") / run_id
            if kind is ArtifactKind.BACKTEST_REPORT
            else Path(run_id) / kind.value
        )
        stored = Path(record.file_path)
        expected = self.root / relative
        manifest = self.root.parent / "restore-manifest.json"
        anchors = (expected.absolute(), relative)
        if stored not in anchors and stored.is_absolute() and not manifest.exists():
            # Explicit artifact_dir stays available on the originating workstation.
            return record if not stored.is_relative_to(self.root.absolute()) else None
        if stored not in anchors and stored not in {
            source / self.root.name / relative
            for source in restored_state_roots(manifest)
        }:
            return None
        current = expected.resolve()
        return (
            replace(record, file_path=str(current))
            if current.is_relative_to(self.root.resolve())
            else None
        )


def restored_state_roots(manifest: Path) -> tuple[Path, ...]:
    """Recover legacy managed-path anchors recorded by the backup recipe."""
    try:
        value = json_loads(manifest.read_bytes())
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(value, dict):
        return ()
    fields = cast(dict[str, object], value)
    entries = fields.get("entries")
    if not isinstance(entries, list) or not any(
        isinstance(entry, dict)
        and cast(dict[str, object], entry).get("path") == "strategy-artifacts"
        and cast(dict[str, object], entry).get("present") is True
        for entry in cast(list[object], entries)
    ):
        return ()
    previous = fields.get("prior_state_roots")
    roots = [fields.get("data_root")]
    if isinstance(previous, list):
        roots.extend(cast(list[object], previous))
    return tuple(
        Path(root)
        for root in roots
        if isinstance(root, str)
        and Path(root).is_absolute()
        and ".." not in Path(root).parts
    )


def resolve_artifact(
    record: StrategyArtifactRecord | None,
    layout: ArtifactFileLayout | None,
) -> StrategyArtifactRecord | None:
    """Resolve configured workstation paths, keeping explicit standalone callers."""
    return (
        layout.resolve(record) if record is not None and layout is not None else record
    )


def backtest_report_file(
    record: StrategyArtifactRecord,
    name: str,
    *,
    verify: bool = True,
) -> Path | None:
    """Resolve one file and check its installed digest when the index has one."""
    if not record.file_path:
        return None
    path = Path(record.file_path) / name
    indexed = "report_files" in record.metadata
    if path.is_symlink() or (indexed and not path.is_file()):
        return None
    if not indexed:
        return path
    files = record.metadata["report_files"]
    digest = (
        cast(dict[str, object], files).get(name) if isinstance(files, dict) else None
    )
    if not isinstance(digest, str):
        return None
    try:
        return path if not verify or sha256_file(path) == digest else None
    except OSError:
        return None


def backtest_report_source(
    record: StrategyArtifactRecord, name: str
) -> str | bytes | None:
    """Return the verified payload itself for indexed files or a legacy path."""
    path = backtest_report_file(record, name, verify=False)
    if path is None:
        return None
    if "report_files" not in record.metadata:
        return str(path)
    # Validated by backtest_report_file.
    digest = cast(dict[str, str], record.metadata["report_files"])[name]
    try:
        content = path.read_bytes()
    except OSError:
        return None
    return content if hashlib.sha256(content).hexdigest() == digest else None


def verify_backtest_report_files(
    layout: ArtifactFileLayout,
    run_id: str,
    file_path: str,
    files: Mapping[str, object],
) -> bool:
    """Check a registered installation at the exact location the product reads."""
    record = layout.resolve(
        StrategyArtifactRecord(
            artifact_id=f"artifact-{run_id}",
            strategy_id="",
            run_id=run_id,
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=file_path,
            metadata={"report_files": dict(files)} if files else {},
        )
    )
    if record is None:
        return False
    known_files = files or {"backtest_report.json": None}
    return "backtest_report.json" in known_files and all(
        Path(name).name == name
        and (path := backtest_report_file(record, name)) is not None
        and path.is_file()
        for name in known_files
    )


def save_historical_inputs_files(
    directory: Path,
    *,
    roster: list[dict[str, object]],
    membership_intervals: list[dict[str, object]],
    participation: pl.DataFrame | pl.LazyFrame,
) -> dict[str, dict[str, object]]:
    """
    写三个大字段文件并返回紧凑摘要（文件名 + sha256 + 行数）.

    原子写走 #641 唯一 tmp 先例；同 run 重放同内容时 rename 幂等覆盖。
    ``participation`` 走 parquet 帧车道（Polars 家规），避免重建 >1GiB 的
    JSON 字符串。
    """
    summary: dict[str, dict[str, object]] = {}
    for name, rows, filename in (
        ("membership_intervals", membership_intervals, _INTERVALS_FILE),
        ("roster", roster, _ROSTER_FILE),
    ):
        path = directory / filename
        atomic_bytes_write(json_dumps_bytes(rows, sort_keys=True), path)
        summary[name] = _file_identity(path, len(rows))
    summary["participation"] = save_participation_file(directory, participation)
    return summary


def verify_historical_inputs_files(record: StrategyArtifactRecord) -> bool:
    """Verify the retained scope and participation bytes before job replay."""
    files = record.metadata.get("evidence_files")
    if not record.file_path or not isinstance(files, dict):
        return False
    expected = {
        "roster": _ROSTER_FILE,
        "membership_intervals": _INTERVALS_FILE,
        "participation": _PARTICIPATION_FILE,
    }
    try:
        for key, filename in expected.items():
            evidence = cast(dict[str, object], files).get(key)
            path = Path(record.file_path) / filename
            fields = (
                cast(dict[str, object], evidence) if isinstance(evidence, dict) else {}
            )
            if (
                fields.get("file") != filename
                or path.is_symlink()
                or sha256_file(path) != fields.get("sha256")
            ):
                return False
    except OSError:
        return False
    return True


def save_participation_file(
    directory: Path,
    frame: pl.DataFrame | pl.LazyFrame,
) -> dict[str, object]:
    """写 participation parquet 并返回单字段摘要（DAILY_PARTICIPATION 同族复用）."""
    path = directory / _PARTICIPATION_FILE
    # 列序冻结为字典序：parquet 字节随首见键序漂移会让同内容重放的 sha256
    # 失配（正确性轴 F4），构造端未来加列/改序不再动摇证据身份。
    frame = frame.select(sorted(frame.collect_schema().names()))
    atomic_write(frame, path)
    rows = pl.scan_parquet(path).select(pl.len()).collect().item()
    return _file_identity(path, rows)


def load_historical_inputs_scope(
    record: StrategyArtifactRecord,
) -> dict[str, object]:
    """
    按 artifact 记录还原 scope 读取面（roster + membership_intervals）.

    新形态：从 ``file_path`` 目录读文件、sha256 校验失败即 fail-closed；
    存量内联形态（无 ``evidence_files``）原样返回 metadata。子 run 刷新证
    据必须复用父 run 冻结 scope，校验失败宁可失败也不静默重查。
    """
    files = record.metadata.get("evidence_files")
    if not isinstance(files, dict) or not files:
        return record.metadata
    if not record.file_path:
        raise StrategyError("historical inputs evidence files lack a file_path anchor")
    entries = cast(dict[str, object], files)
    scope: dict[str, object] = dict(record.metadata)
    directory = Path(record.file_path)
    for name in _SCOPE_FIELDS:
        entry = entries.get(name)
        if not isinstance(entry, dict) or "file" not in entry or "sha256" not in entry:
            raise StrategyError(
                f"historical inputs evidence summary is incomplete: {name}"
            )
        fields = cast(dict[str, object], entry)
        path = directory / str(fields["file"])
        # 一次读取、对读到的字节做校验（正确性轴 F3）：hash 与内容若分开两
        # 次打开，间隙换文件会校验 A 返回 B。
        data = path.read_bytes() if path.is_file() else b""
        if not data or hashlib.sha256(data).hexdigest() != str(fields["sha256"]):
            raise StrategyError(
                f"historical inputs evidence file checksum mismatch: {name}"
            )
        rows: object = json_loads(data)
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) for row in cast(list[object], rows)
        ):
            raise StrategyError(f"historical inputs evidence file is malformed: {name}")
        scope[name] = cast(list[dict[str, object]], rows)
    return scope


class ParticipationEvidenceError(StrategyError):
    """The indexed participation evidence could not be read or verified."""


def _participation_scan(
    record: StrategyArtifactRecord,
) -> tuple[str, pl.LazyFrame, pl.Schema]:
    """Verify the exact bytes scanned; never reopen a checked path for parsing."""
    files = record.metadata.get("evidence_files")
    if not isinstance(files, dict) or not record.file_path:
        raise ParticipationEvidenceError(
            "daily participation evidence files are missing"
        )
    entry = cast(dict[str, object], files).get("participation")
    if not isinstance(entry, dict) or "file" not in entry or "sha256" not in entry:
        raise ParticipationEvidenceError(
            "daily participation evidence summary is incomplete"
        )
    fields = cast(dict[str, object], entry)
    if fields["file"] != _PARTICIPATION_FILE:
        raise ParticipationEvidenceError(
            "daily participation evidence filename is invalid"
        )
    path = Path(record.file_path) / _PARTICIPATION_FILE
    try:
        if path.is_symlink():
            raise ParticipationEvidenceError(
                "daily participation evidence file is a symlink"
            )
        content = path.read_bytes()
    except FileNotFoundError as exc:
        raise ParticipationEvidenceError(
            "daily participation evidence file is missing"
        ) from exc
    except OSError as exc:
        raise ParticipationEvidenceError(
            "daily participation evidence file is unreadable"
        ) from exc
    identity = hashlib.sha256(content).hexdigest()
    if identity != fields["sha256"]:
        raise ParticipationEvidenceError(
            "daily participation evidence file checksum mismatch"
        )
    try:
        frame = pl.scan_parquet(content)
        schema = frame.collect_schema()
    except pl.exceptions.PolarsError as exc:
        raise ParticipationEvidenceError(
            "daily participation evidence is not valid Parquet"
        ) from exc
    if schema and not {"instrument_id", "trade_date", "status"}.issubset(schema):
        raise ParticipationEvidenceError(
            "daily participation evidence schema is incomplete"
        )
    return identity, frame, schema


def participation_summary(record: StrategyArtifactRecord) -> dict[str, object]:
    """A bounded summary, including the identity required for subsequent pages."""
    identity, frame, schema = _participation_scan(record)
    if not schema:
        return {
            "identity": identity,
            "rows": 0,
            "start": None,
            "end": None,
            "statuses": {},
        }
    bounds = (
        frame.select(
            pl.len().alias("rows"),
            pl.col("trade_date").min().alias("start"),
            pl.col("trade_date").max().alias("end"),
        )
        .collect()
        .row(0, named=True)
    )
    counts = frame.group_by("status").len().collect()
    return {"identity": identity, **bounds, "statuses": dict(counts.iter_rows())}


def participation_page(
    record: StrategyArtifactRecord,
    *,
    identity: str,
    trade_date: str | None = None,
    status: str | None = None,
    offset: int = 0,
    limit: int = 100,
) -> dict[str, object]:
    """Filter and page a fixed run's file without expanding the full table."""
    if not 1 <= limit <= _MAX_PARTICIPATION_PAGE or offset < 0:
        raise StrategyError("participation page requires limit 1..500 and offset >= 0")
    actual, frame, schema = _participation_scan(record)
    if identity != actual:
        raise StrategyError("participation evidence changed; reopen the request")
    if not schema:
        return {"identity": actual, "total": 0, "offset": offset, "items": []}
    if trade_date is not None:
        frame = frame.filter(pl.col("trade_date") == trade_date)
    coverage: dict[str, object] = {}
    if "factor_candidates" in schema:
        if trade_date is not None:
            counts = (
                frame.select("factor_candidates", "factor_available").limit(1).collect()
            )
            if counts.height and counts.item(0, 0) is not None:
                coverage = counts.row(0, named=True)
        frame = frame.drop("factor_candidates", "factor_available")
    if status is not None:
        frame = frame.filter(pl.col("status") == status)
    total = frame.select(pl.len()).collect().item()
    rows = frame.sort("trade_date", "instrument_id").slice(offset, limit).collect()
    return {
        "identity": actual,
        "total": total,
        "offset": offset,
        "items": rows.to_dicts(),
        **coverage,
    }


def _file_identity(path: Path, rows: int) -> dict[str, object]:
    """文件身份 = 文件名 + 内容 sha256（重放等价判定即比较该身份）."""
    return {"file": path.name, "rows": rows, "sha256": sha256_file(path)}


def is_track2_rerun_pinned(
    record: StrategyRunRecord,
    config: Mapping[str, object],
) -> bool:
    """Return whether a 5-block Track 2 backtest run carries an immutable rerun pin."""
    spec_hash = config.get("spec_hash")
    return (
        record.mode == "backtest"
        and config.get("engine_track") == "track2"
        and not config.get("resume_from_run_id")
        and record.strategy_version.isdecimal()
        and int(record.strategy_version) > 0
        and isinstance(spec_hash, str)
        and re.fullmatch(r"[a-f0-9]{64}", spec_hash) is not None
    )


def workbench_rerun_pin(
    record: StrategyRunRecord,
    config: Mapping[str, object],
    inputs: StrategyArtifactRecord | None,
) -> tuple[int, str] | None:
    """Resolve the same original identity for the request view and rerun command."""
    if (
        record.mode != "backtest"
        or record.status != "completed"
        or inputs is None
        or inputs.strategy_id != record.strategy_id
        or inputs.metadata.get("input_status") != "ready"
        or inputs.metadata.get("purpose")
        not in ("ordinary_backtest", "historical_reconstruction")
        or config.get("resume_from_run_id")
        or config.get("research_snapshot_id")
        or "data_catalog_identities" in config
        or not record.strategy_version.isdecimal()
    ):
        return None
    version = int(record.strategy_version)
    data_version = inputs.metadata.get("data_version_id")
    if (
        version <= 0
        or not isinstance(data_version, str)
        or (
            re.fullmatch(r"[a-f0-9]{64}", data_version) is None
            and re.fullmatch(r"lake-v2:[a-z0-9_]+:gen-[0-9]+", data_version) is None
        )
        or config.get("data_version_id") not in (None, data_version)
    ):
        return None
    return version, data_version
