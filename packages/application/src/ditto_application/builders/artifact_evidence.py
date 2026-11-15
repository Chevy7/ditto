"""
HISTORICAL_INPUTS 大体量证据字段的文件化与校验读取（票 local-034）.

SQLite 单字符串上限 ~1GiB：全市场池的 ``participation``（成员×交易日）内联
metadata 会溢出并吞掉主流程结果。本模块把 roster / membership_intervals /
participation 落成 state root 下文件产物（小行集 JSON、帧 parquet），
metadata 只留紧凑摘要（行数 + 文件身份 = 文件名 + sha256）。一律文件化，
无大小阈值分支；存量内联形态的 artifact 由读取侧兼容（无 ``evidence_files``
键即原样返回）。文件与 state root 同寿（证据保留语义），artifact 归档不删
文件。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import orjson
import polars as pl
from ditto_platform.foundation import atomic_bytes_write, atomic_write
from ditto_platform.foundation.util.io import sha256_file
from ditto_strategy.models import StrategyArtifactRecord

from ditto_application.exceptions import AppBuilderError

_ROSTER_FILE = "roster.json"
_INTERVALS_FILE = "membership_intervals.json"
_PARTICIPATION_FILE = "participation.parquet"
# 读取面只消费 scope 两字段；participation 无 metadata 消费者，仅留文件身份。
_SCOPE_FIELDS = ("membership_intervals", "roster")


@dataclass(frozen=True)
class ArtifactFileLayout:
    """
    大体量证据文件布局（state root 下 per-run 持久目录）.

    显式定位（对齐 FreezeScratchLayout 先例）：由部署层从 state root 派生
    注入；与 scratch 不同，本目录不随 run 结束回收。
    """

    root: Path

    def historical_inputs_dir(self, run_id: str) -> Path:
        """Per-artifact 证据目录；run_id 身份隔离并发运行."""
        return self.root / run_id / "historical_inputs"


def save_historical_inputs_files(
    directory: Path,
    *,
    roster: list[dict[str, object]],
    membership_intervals: list[dict[str, object]],
    participation: list[dict[str, object]],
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
        atomic_bytes_write(orjson.dumps(rows, option=orjson.OPT_SORT_KEYS), path)
        summary[name] = _file_identity(path, len(rows))
    participation_path = directory / _PARTICIPATION_FILE
    # from_dicts 拒绝空列表（NoDataError）：0 行冻结证据也要落可回读的空帧。
    frame = pl.from_dicts(participation) if participation else pl.DataFrame()
    atomic_write(frame, participation_path)
    summary["participation"] = _file_identity(participation_path, len(participation))
    return summary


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
        raise AppBuilderError(
            "historical inputs evidence files lack a file_path anchor"
        )
    entries = cast(dict[str, object], files)
    scope: dict[str, object] = dict(record.metadata)
    directory = Path(record.file_path)
    for name in _SCOPE_FIELDS:
        entry = entries.get(name)
        if not isinstance(entry, dict) or "file" not in entry or "sha256" not in entry:
            raise AppBuilderError(
                f"historical inputs evidence summary is incomplete: {name}"
            )
        fields = cast(dict[str, object], entry)
        path = directory / str(fields["file"])
        if not path.is_file() or sha256_file(path) != str(fields["sha256"]):
            raise AppBuilderError(
                f"historical inputs evidence file checksum mismatch: {name}"
            )
        rows: object = orjson.loads(path.read_bytes())
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) for row in cast(list[object], rows)
        ):
            raise AppBuilderError(
                f"historical inputs evidence file is malformed: {name}"
            )
        scope[name] = cast(list[dict[str, object]], rows)
    return scope


def _file_identity(path: Path, rows: int) -> dict[str, object]:
    """文件身份 = 文件名 + 内容 sha256（重放等价判定即比较该身份）."""
    return {"file": path.name, "rows": rows, "sha256": sha256_file(path)}
