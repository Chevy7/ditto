"""大字段文件化的保存/读取/重放语义（票 local-034）."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_strategy.errors import StrategyError
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import (
    ArtifactFileLayout,
    backtest_report_file,
    backtest_report_source,
    load_historical_inputs_scope,
    participation_page,
    participation_summary,
    save_historical_inputs_files,
    save_participation_file,
)
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)

_INTERVALS: list[dict[str, object]] = [
    {"instrument_id": 2000001, "effective_from": "2014-01-01", "effective_to": None},
    {"instrument_id": 2000002, "effective_from": "2014-10-20", "effective_to": None},
]
_ROSTER: list[dict[str, object]] = [
    {
        "instrument_id": 2000001,
        "list_date": "2012-05-28",
        "delist_date": None,
        "ticker": "510300",
        "exchange": "XSHG",
        "asset_class": "etf",
        "source_ticker": "510300.SH",
        "effective_from": "2014-01-01",
        "effective_to": None,
    },
]
_PARTICIPATION = [
    {
        "instrument_id": 2000001,
        "symbol": "510300.SH",
        "trade_date": "2014-10-13",
        "status": "listed",
        "warmup_available": True,
        "warmup_required": 5,
        "execution_rule": "no_restriction",
    },
    {
        "instrument_id": 2000001,
        "symbol": "510300.SH",
        "trade_date": "2014-10-14",
        "status": "listed",
        "warmup_available": True,
        "warmup_required": 5,
        "execution_rule": "no_restriction",
    },
]


def _record(tmp_path: Path, **metadata_extra: object) -> StrategyArtifactRecord:
    directory = ArtifactFileLayout(tmp_path).artifact_dir("run-1", "historical_inputs")
    summary = save_historical_inputs_files(
        directory,
        roster=list(_ROSTER),
        membership_intervals=list(_INTERVALS),
        participation=pl.DataFrame(_PARTICIPATION),
    )
    return StrategyArtifactRecord(
        artifact_id="run-1:historical_inputs",
        strategy_id="momentum-etf",
        run_id="run-1",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path=str(directory),
        metadata={
            "purpose": "historical_reconstruction",
            "evidence_files": summary,
            **metadata_extra,
        },
    )


def test_roundtrip_restores_scope_read_surface(tmp_path: Path) -> None:
    record = _record(tmp_path)
    scope = load_historical_inputs_scope(record)
    assert scope["membership_intervals"] == _INTERVALS
    assert scope["roster"] == _ROSTER
    # participation 无 metadata 消费者：只留行数与文件身份，不还原进 scope。
    assert "participation" not in scope
    summary = cast(dict[str, dict[str, object]], record.metadata["evidence_files"])
    assert summary["participation"]["rows"] == 2
    participation = pl.read_parquet(
        Path(record.file_path) / str(summary["participation"]["file"])
    )
    assert participation.to_dicts() == _PARTICIPATION


def test_legacy_inline_metadata_passes_through_unchanged() -> None:
    record = StrategyArtifactRecord(
        artifact_id="legacy:historical_inputs",
        strategy_id="momentum-etf",
        run_id="legacy",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path="",
        metadata={"roster": list(_ROSTER), "membership_intervals": list(_INTERVALS)},
    )
    assert load_historical_inputs_scope(record) is record.metadata


def test_checksum_mismatch_fails_closed(tmp_path: Path) -> None:
    record = _record(tmp_path)
    roster_path = Path(record.file_path) / "roster.json"
    roster_path.write_bytes(
        json.dumps([], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    with pytest.raises(StrategyError, match="checksum mismatch: roster"):
        load_historical_inputs_scope(record)


def test_missing_evidence_file_fails_closed(tmp_path: Path) -> None:
    record = _record(tmp_path)
    (Path(record.file_path) / "membership_intervals.json").unlink()
    with pytest.raises(StrategyError, match="checksum mismatch"):
        load_historical_inputs_scope(record)


def test_empty_payloads_write_loadable_files(tmp_path: Path) -> None:
    directory = ArtifactFileLayout(tmp_path).artifact_dir("empty", "historical_inputs")
    summary = save_historical_inputs_files(
        directory, roster=[], membership_intervals=[], participation=pl.DataFrame()
    )
    assert {name: entry["rows"] for name, entry in summary.items()} == {
        "membership_intervals": 0,
        "roster": 0,
        "participation": 0,
    }
    record = StrategyArtifactRecord(
        artifact_id="empty:historical_inputs",
        strategy_id="momentum-etf",
        run_id="empty",
        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
        file_path=str(directory),
        metadata={"evidence_files": summary},
    )
    scope = load_historical_inputs_scope(record)
    assert scope["roster"] == []
    assert scope["membership_intervals"] == []


def test_metadata_size_is_independent_of_participation_scale(tmp_path: Path) -> None:
    """>1GiB metadata 形态（票 local-034 根因）：行数放大，摘要保持紧凑."""
    rows = [
        {
            "instrument_id": iid,
            "symbol": f"{iid:06d}.SZ",
            "trade_date": "2014-10-13",
            "status": "listed",
            "warmup_available": True,
            "warmup_required": 5,
            "execution_rule": "no_restriction",
        }
        for iid in range(1, 100_001)
    ]
    directory = ArtifactFileLayout(tmp_path).artifact_dir("scale", "historical_inputs")
    summary = save_historical_inputs_files(
        directory,
        roster=list(_ROSTER),
        membership_intervals=list(_INTERVALS),
        participation=pl.DataFrame(rows),
    )
    assert summary["participation"]["rows"] == 100_000
    assert (
        len(
            json.dumps(
                {"evidence_files": summary}, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        )
        < 10_000
    )


def test_service_replay_of_identical_file_identity_is_idempotent(
    tmp_path: Path,
) -> None:
    """同 run 重放：文件身份（sha256）等价于旧内联内容比较，不炸不双写."""
    record = _record(tmp_path)
    rows: dict[str, StrategyArtifactRecord] = {}
    writer = MagicMock(spec=SQLiteStrategyArtifactWriter)
    writer.save.side_effect = lambda candidate: (
        rows.setdefault(candidate.artifact_id, candidate) is candidate
    )
    reader = MagicMock(spec=SQLiteStrategyArtifactReader)
    reader.get.side_effect = rows.get
    service = StrategyArtifactService(reader=reader, writer=writer)
    assert service.save_artifact(record) is record
    # 重放：重建同内容 run（重写文件后重新摘要）→ 等价判定通过，返回既有行。
    replay = _record(tmp_path)
    assert service.save_artifact(replay) is record
    assert len(rows) == 1
    # 同 ID 不同内容仍按既有语义响亮冲突。
    conflicting = _record(tmp_path, purpose="tampered")
    with pytest.raises(ValueError, match="Artifact ID conflict"):
        service.save_artifact(conflicting)


def test_daily_participation_summary_pages_and_tampering(tmp_path: Path) -> None:
    """Bounded pages share the exact verified file identity and stable ordering."""
    directory = ArtifactFileLayout(tmp_path).artifact_dir(
        "run-9", "daily_participation"
    )
    entry = save_participation_file(directory, pl.DataFrame(_PARTICIPATION))
    record = StrategyArtifactRecord(
        artifact_id="run-9:daily_participation",
        strategy_id="momentum-etf",
        run_id="run-9",
        artifact_type=ArtifactKind.DAILY_PARTICIPATION,
        file_path=str(directory),
        metadata={"evidence_files": {"participation": entry}},
    )
    summary = participation_summary(record)
    assert summary == {
        "identity": entry["sha256"],
        "rows": 2,
        "start": "2014-10-13",
        "end": "2014-10-14",
        "statuses": {"listed": 2},
    }
    identity = str(summary["identity"])
    first = participation_page(record, identity=identity, limit=1)
    second = participation_page(record, identity=identity, offset=1, limit=1)
    assert first["items"] == _PARTICIPATION[:1]
    assert second["items"] == _PARTICIPATION[1:]
    assert first["total"] == second["total"] == 2
    assert (
        participation_page(record, identity=identity, trade_date="2014-10-14")["items"]
        == _PARTICIPATION[1:]
    )
    assert participation_page(record, identity=identity, status="absent")["total"] == 0
    with pytest.raises(StrategyError, match="changed"):
        participation_page(record, identity="0" * 64)
    with pytest.raises(StrategyError, match="limit"):
        participation_page(record, identity=identity, limit=501)
    # 篡改文件后查询 fail-closed，不回退空行冒充证据。
    (directory / "participation.parquet").write_bytes(b"tampered")
    with pytest.raises(StrategyError, match="daily participation"):
        participation_summary(record)


def test_historical_evidence_record_serves_participation_fallback(
    tmp_path: Path,
) -> None:
    """无 DAILY 行的阻断 run：get_request 兜底经 HISTORICAL_INPUTS 还原（F1）."""
    blocked = _record(tmp_path)
    assert blocked.artifact_type == ArtifactKind.HISTORICAL_INPUTS
    assert participation_summary(blocked)["rows"] == 2


def test_legacy_report_file_cannot_follow_a_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.json"
    outside.write_text("{}")
    directory = tmp_path / "backtest-reports" / "run"
    directory.mkdir(parents=True)
    (directory / "backtest_report.json").symlink_to(outside)
    indexed = StrategyArtifactRecord(
        artifact_id="old",
        strategy_id="strategy",
        run_id="run",
        artifact_type=ArtifactKind.BACKTEST_REPORT,
        file_path=str(directory),
    )
    assert backtest_report_file(indexed, "backtest_report.json") is None


def test_report_source_passes_the_verified_payload_to_the_consumer(
    tmp_path: Path,
) -> None:
    path = tmp_path / "backtest_report.json"
    original = b'{"net":123}'
    path.write_bytes(original)
    indexed = StrategyArtifactRecord(
        artifact_id="indexed",
        strategy_id="strategy",
        run_id="run",
        artifact_type=ArtifactKind.BACKTEST_REPORT,
        file_path=str(tmp_path),
        metadata={"report_files": {path.name: sha256(original).hexdigest()}},
    )
    source = backtest_report_source(indexed, path.name)
    path.write_bytes(b'{"net":999}')
    assert source == original
    assert backtest_report_source(indexed, path.name) is None
