"""
#446 工作站备份配方：停写→按真实运行时清单备份→校验→恢复演练.

单用户本地工作站的唯一备份入口。恢复边界＝灾后恢复当前可用状态：
账本/agent/策略治理/holdout 消费事实必须可恢复；数据层不可重拉事实
（目录/摄取证据账本＋provider payload 留存）按同一清单备份；旧实验
artifact 与 payload 留存是证据树，缺失不阻断恢复但对应历史显式不可
重放。不提供自动调度、引用垃圾回收或云备份。

用法（详见 docs/operations/workstation-backup-recipe.md）::

    python -m ditto_apps.scripts.workstation_backup_recipe backup \
        --data-root <root> --backup-dir <dir>
    python -m ditto_apps.scripts.workstation_backup_recipe restore \
        --backup-dir <dir> --data-root <root>
    python -m ditto_apps.scripts.workstation_backup_recipe verify \
        --data-root <root>
"""

from __future__ import annotations

import argparse
import ctypes
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import date
from hashlib import file_digest
from pathlib import Path
from shutil import copy2
from typing import Any

import orjson
from ditto_application.artifact_evidence import (
    ArtifactFileLayout,
    restored_state_roots,
    verify_backtest_report_files,
)
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_platform.foundation.storage.payload_backup import (
    PayloadBackupError,
    backup_payload_tree,
    inspect_payload_tree,
    restore_payload_tree,
)
from ditto_platform.foundation.storage.sqlite_backup import (
    SQLiteBackupError,
    backup_database,
    inspect_database,
    restore_database,
)

from ditto_apps.models.close_session import (
    CloseAdjustmentReceipt,
    CloseDeadlineReceipt,
    ClosePublicationReceipt,
    CloseReleaseVerification,
)
from ditto_apps.registry.contexts.canonical_recovery import (
    canonical_backup_window,
    inspect_canonical_recovery,
    unavailable_close_recovery_witnesses,
    verify_close_recovery_bindings,
)
from ditto_apps.registry.contexts.ingestion import CLOSE_SESSION_EVIDENCE_PATH
from ditto_apps.registry.infra.retained_fuyao import RETAINED_ADJUSTMENTS_PATH

__all__ = [
    "EVIDENCE_TREES",
    "RECIPE_DATABASES",
    "backup_workstation_state",
    "main",
    "restore_workstation_state",
    "verify_workstation_state",
]


# 真实运行时物理库清单（#446 + local-050：7 个物理 SQLite 文件，非三个逻辑域）。
# env 覆盖（SQLITE_PATH/DITTO_TRADING_SQLITE_PATH）的部署在文档中
# 单独说明：本配方按默认相对路径操作，覆盖部署须先停写并显式传根。
# 域未初始化语义（#630）：库文件连同其父目录一起缺失＝该域从未初始化，
# manifest 记 present:false（恢复后该域无状态）；父目录存在而库缺失＝
# 必需对象缺失，fail closed。
RECIPE_DATABASES: tuple[str, ...] = (
    "metadata/metadata.sqlite",  # 数据 catalog + 策略治理/激活事实
    "canonical/catalog.sqlite",  # 当前规范发布及撤销状态
    "research/research.sqlite",  # 实验规格/run + holdout 消费事实
    "trading/trading.sqlite",  # paper/manual 账本与账户事件日志
    "agent/agent.sqlite",  # agent 运行状态
    "agent/agent-presentation.sqlite3",
    "agent/agent-shadow/decision-opinion.sqlite",
)

_BACKUP_SCHEMA = "ditto.workstation-backup-recipe.v4"
_LEGACY_SCHEMA = "ditto.workstation-backup-recipe.v3"
_CLOSE_EVIDENCE_TREES: tuple[tuple[str, str], ...] = (
    (CLOSE_SESSION_EVIDENCE_PATH, "收盘发布、截止与补偿记录未留存"),
    (RETAINED_ADJUSTMENTS_PATH, "Fuyao 对账原件未留存"),
)

# 证据树（#630）：备份时存在则必须带内容身份恢复；缺失不阻断当前
# 状态恢复，但按树记录对应历史显式不可重放。
EVIDENCE_TREES: tuple[tuple[str, str], ...] = (
    ("canonical/versions", "规范发布清单未初始化"),
    ("canonical/objects", "规范发布内容未初始化"),
    ("source_observations", "原始源观察档案未初始化; 旧归一载荷无法恢复丢失字段"),
    ("strategy-artifacts", "策略运行文件缺失; 相关运行须重新计算"),
    # 旧实验 artifact：缺失→旧实验不可重放（#446 语义不变）。
    ("research/artifacts", "旧实验 artifact 缺失: 当前状态可恢复, 旧实验不可重放"),
    # 数据层原始载荷留存（内容寻址，对账/审计/重放的锚，#621 三件套）：
    # 缺失→当前数据仍可读, 历史 payload 证据与对账锚不可重放。
    (
        "provider_payloads",
        "provider payload 留存缺失: 当前状态可恢复, 历史对账/审计锚不可重放",
    ),
    *_CLOSE_EVIDENCE_TREES,
)

# 每库一条必须可读的业务事实检查（不只检查库能打开/行数相同）。
# (数据库相对路径, 事实名称, 查询)
REQUIRED_FACTS: tuple[tuple[str, str, str], ...] = (
    (
        "trading/trading.sqlite",
        "paper/manual 账本会话",
        "SELECT COUNT(*) FROM paper_sessions",
    ),
    (
        "trading/trading.sqlite",
        "账户事件日志",
        "SELECT COUNT(*) FROM account_journal_events",
    ),
    (
        "metadata/metadata.sqlite",
        "当前策略激活指针",
        "SELECT COUNT(*) FROM strategy_active_pointer",
    ),
    (
        "metadata/metadata.sqlite",
        "策略激活事件",
        "SELECT COUNT(*) FROM strategy_activation_event",
    ),
    (
        "metadata/metadata.sqlite",
        "数据目录条目",
        "SELECT COUNT(*) FROM data_catalog_entries",
    ),
    (
        "metadata/metadata.sqlite",
        "摄取证据账本",
        "SELECT COUNT(*) FROM ingestion_log",
    ),
    (
        "metadata/metadata.sqlite",
        "分区完成证据",
        "SELECT COUNT(*) FROM ingestion_partition_checkpoints",
    ),
    (
        "metadata/metadata.sqlite",
        "供应商快照证据",
        "SELECT COUNT(*) FROM provider_snapshots",
    ),
    (
        "metadata/metadata.sqlite",
        "证券身份",
        "SELECT COUNT(*) FROM instrument",
    ),
    (
        "metadata/metadata.sqlite",
        "交易日历",
        "SELECT COUNT(*) FROM trading_calendar",
    ),
    (
        "research/research.sqlite",
        "holdout 消费事实",
        "SELECT COUNT(*) FROM holdout_claim",
    ),
    ("agent/agent.sqlite", "agent 会话状态", "SELECT COUNT(*) FROM agent_sessions"),
)


class RecipeError(RuntimeError):
    """备份配方执行失败（fail closed）。"""


def _require_dir(path: Path) -> Path:
    if not path.is_dir():
        raise RecipeError(f"directory does not exist: {path}")
    return path


def _database_presence(data_root: Path, relative: str) -> Path | None:
    """Return the present database path; None when the domain is uninitialized."""
    source = data_root / relative
    if source.exists():
        return source
    if source.parent.is_dir():
        raise RecipeError(f"required database missing: {source}")
    return None


def _apfs_clone_copy() -> Callable[[Path, Path], None]:
    """Use independent APFS inodes with shared extents, with no full-copy fallback."""
    if sys.platform != "darwin":
        raise RecipeError("APFS clone mode requires macOS")
    clonefile = ctypes.CDLL(None, use_errno=True).clonefile
    clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    clonefile.restype = ctypes.c_int

    def copy(source: Path, target: Path) -> None:
        if clonefile(os.fsencode(source), os.fsencode(target), 0) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), target)

    return copy


def backup_workstation_state(
    *, data_root: Path, backup_dir: Path, clone: bool = False
) -> dict[str, Any]:
    """Back up stopped writers while excluding canonical publication."""
    data_root = _require_dir(data_root)
    try:
        with canonical_backup_window(data_root):
            _validate_canonical(data_root)
            close_evidence = _validate_close_references(data_root)
            return _backup_stopped_state(
                data_root=data_root,
                backup_dir=backup_dir,
                close_evidence=close_evidence,
                copy_file=_apfs_clone_copy() if clone else copy2,
            )
    except ValueError as error:
        raise RecipeError(str(error)) from error


def _validate_canonical(data_root: Path) -> dict[str, str]:
    """Read current files for recovery, retaining revocation restrictions."""
    try:
        return inspect_canonical_recovery(data_root)
    except (ValueError, OSError, sqlite3.Error) as error:
        raise RecipeError(
            f"canonical current data is not recoverable: {error}"
        ) from error


def _validate_close_references(data_root: Path) -> dict[str, Any]:
    """Verify usable publication and adjustment evidence across the close archive."""
    root = data_root / CLOSE_SESSION_EVIDENCE_PATH
    claims: set[tuple[date, str, str]] = set()
    current_claims: set[tuple[date, str, str]] = set()
    proofs: list[CloseReleaseVerification] = []
    digests: set[str] = set()
    unreadable: list[str] = []
    for path, receipt in _close_evidence_receipts(root, unreadable):
        adjustment = (
            receipt.adjustment_reconciliation
            if isinstance(receipt, CloseDeadlineReceipt)
            else receipt
        )
        if (
            isinstance(adjustment, CloseAdjustmentReceipt)
            and adjustment.fuyao_sha256
            and adjustment.status != "secondary_unavailable"
        ):
            digests.add(adjustment.fuyao_sha256)
        publication = (
            receipt.publication
            if isinstance(receipt, CloseDeadlineReceipt)
            else receipt
        )
        if isinstance(publication, ClosePublicationReceipt):
            qualified = _qualified_close_claims(publication)
            claims.update(qualified)
            if path.parent == root:
                current_claims.update(qualified)
        elif isinstance(receipt, CloseReleaseVerification):
            proofs.append(receipt)
    try:
        versions = verify_close_recovery_bindings(data_root, claims, proofs)
        unavailable = unavailable_close_recovery_witnesses(
            data_root, root, current_claims
        )
    except (ValueError, OSError, sqlite3.Error) as error:
        raise RecipeError(f"close recovery binding insufficient: {error}") from error
    _validate_fuyao_originals(data_root, digests)
    return {
        "canonical_versions": versions,
        "fuyao_originals": len(digests),
        "unreadable_receipts": unreadable,
        "unavailable_current_witnesses": unavailable,
    }


def _close_evidence_receipts(
    root: Path, unreadable: list[str]
) -> Iterator[
    tuple[
        Path,
        ClosePublicationReceipt
        | CloseDeadlineReceipt
        | CloseAdjustmentReceipt
        | CloseReleaseVerification,
    ]
]:
    for pattern, model in (
        ("????-??-??.json", ClosePublicationReceipt),
        ("publications/*/*.json", ClosePublicationReceipt),
        ("deadlines/*/*.json", CloseDeadlineReceipt),
        ("adjustments/*/*.json", CloseAdjustmentReceipt),
        ("verified-publications/**/*.json", CloseReleaseVerification),
    ):
        for path in sorted(root.glob(pattern)):
            try:
                receipt = model.model_validate_json(path.read_bytes())
            except ValueError:
                # Keep the raw receipt, but do not claim its business state recovered.
                unreadable.append(path.relative_to(root).as_posix())
                continue
            except OSError as exc:
                raise RecipeError(f"unable to read close receipt: {path}") from exc
            yield path, receipt


def _qualified_close_claims(
    receipt: ClosePublicationReceipt,
) -> set[tuple[date, str, str]]:
    if receipt.status != "published" and not receipt.scope_issues:
        return set()
    return {
        (receipt.trade_date, scope, version)
        for scope, version in (
            (FULL_A_SHARE_HISTORY, receipt.data_version_id),
            (CLOSE_ETF_HISTORY, receipt.etf_data_version_id),
        )
        if version is not None and scope not in (receipt.scope_issues or {})
    }


def _validate_fuyao_originals(data_root: Path, digests: set[str]) -> None:
    for digest in sorted(digests):
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise RecipeError(f"invalid close Fuyao reference: {digest}")
        relative = f"{RETAINED_ADJUSTMENTS_PATH}/{digest}.parquet"
        try:
            with (data_root / relative).open("rb") as stream:
                checksum = file_digest(stream, "sha256").hexdigest()
        except OSError as exc:
            raise RecipeError(
                f"required close Fuyao original missing: {relative}"
            ) from exc
        if checksum != digest:
            raise RecipeError(f"close Fuyao original checksum mismatch: {relative}")


def _backup_stopped_state(
    *,
    data_root: Path,
    backup_dir: Path,
    close_evidence: dict[str, Any],
    copy_file: Callable[[Path, Path], object],
) -> dict[str, Any]:
    """按清单备份全部物理库与证据树，写 manifest 并逐项校验."""
    data_root = _require_dir(data_root)
    if backup_dir.exists():
        raise RecipeError(f"backup dir already exists: {backup_dir}")
    backup_dir.mkdir(parents=True)
    entries: list[dict[str, Any]] = []
    try:
        for relative in RECIPE_DATABASES:
            source = _database_presence(data_root, relative)
            if source is None:
                entries.append(
                    {
                        "kind": "database",
                        "path": relative,
                        "present": False,
                        "note": "域未初始化: 恢复后该域无状态",
                    }
                )
                continue
            report = backup_database(source, backup_dir / relative)
            entries.append(
                {
                    "kind": "database",
                    "path": relative,
                    "sha256": report.sha256,
                    "size_bytes": report.size_bytes,
                    "logical_sha256": report.logical_sha256,
                    "integrity_check": report.integrity_check,
                }
            )
        for relative, _absent_note in EVIDENCE_TREES:
            source = data_root / relative
            if not source.exists():
                entries.append(
                    {"kind": "evidence_tree", "path": relative, "present": False}
                )
                continue
            report = backup_payload_tree(
                source, backup_dir / relative, copy_file=copy_file
            )
            entries.append(
                {
                    "kind": "evidence_tree",
                    "path": relative,
                    "present": True,
                    "sha256": report.root_sha256,
                    "file_count": len(report.files),
                }
            )
        manifest = {
            "schema": _BACKUP_SCHEMA,
            "data_root": str(data_root),
            "prior_state_roots": [
                str(path)
                for path in restored_state_roots(data_root / "restore-manifest.json")
            ],
            "entries": entries,
            "close_evidence": close_evidence,
        }
        (backup_dir / "manifest.json").write_bytes(
            orjson.dumps(manifest, option=orjson.OPT_INDENT_2)
        )
    except (RecipeError, SQLiteBackupError, PayloadBackupError):
        raise
    except OSError as exc:
        raise RecipeError(f"backup failed: {exc}") from exc
    return manifest


def restore_workstation_state(
    *,
    backup_dir: Path,
    data_root: Path,
    clone: bool = False,
) -> dict[str, Any]:
    """按 manifest 恢复全部物理库；证据树缺失时显式声明不可重放."""
    backup_dir = _require_dir(backup_dir)
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RecipeError(f"manifest missing: {manifest_path}")
    manifest = _read_manifest(manifest_path)
    entries = _recovery_entries(manifest)
    _preflight(backup_dir, entries)
    _validate_canonical(backup_dir)
    close_evidence = _validate_close_references(backup_dir)
    if data_root.exists() and any(data_root.iterdir()):
        raise RecipeError(
            f"restore target must be empty: {data_root} "
            + "(move the old root aside, verify after restore)"
        )
    clone_file = _apfs_clone_copy() if clone else None
    restored: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise RecipeError("malformed manifest entry")
        relative = str(entry.get("path"))
        source = backup_dir / relative
        if entry.get("kind") == "database":
            restored.append(
                _restore_database_entry(
                    entry=entry,
                    source=source,
                    target=data_root / relative,
                    clone_file=clone_file,
                )
            )
        elif entry.get("kind") == "evidence_tree":
            restored.append(
                _restore_tree_entry(
                    entry=entry,
                    source=source,
                    target=data_root / relative,
                    copy_file=clone_file or copy2,
                )
            )
        else:
            raise RecipeError(f"unknown manifest entry kind: {entry.get('kind')!r}")
    data_root.mkdir(parents=True, exist_ok=True)
    (data_root / "restore-manifest.json").write_bytes(orjson.dumps(manifest))
    return {"restored": restored, "close_evidence": close_evidence}


def _restore_database_entry(
    *,
    entry: dict[str, Any],
    source: Path,
    target: Path,
    clone_file: Callable[[Path, Path], None] | None,
) -> dict[str, Any]:
    """恢复一个必需库；未初始化域零写入并留痕."""
    if entry.get("present") is False:
        return {
            "path": entry["path"],
            "restored": False,
            "note": "域未初始化: 恢复后该域无状态",
        }
    if not source.exists():
        raise RecipeError(f"required backup missing: {source}")
    if clone_file is None:
        report = restore_database(source, target)
    else:
        wal = source.with_name(source.name + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise RecipeError(f"backup has a nonempty SQLite WAL: {entry['path']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            clone_file(source, target)
        except OSError as error:
            raise RecipeError(
                f"database clone failed: {entry['path']}: {error}"
            ) from error
        report = inspect_database(target)
    if report.logical_sha256 != entry["logical_sha256"]:
        raise RecipeError(f"restored business facts mismatch: {entry['path']}")
    return {
        "path": entry["path"],
        "sha256": report.sha256,
        "integrity_check": report.integrity_check,
    }


def _restore_tree_entry(
    *,
    entry: dict[str, Any],
    source: Path,
    target: Path,
    copy_file: Callable[[Path, Path], object],
) -> dict[str, Any]:
    """恢复一个证据树；缺失时按树记录不可重放声明."""
    note = entry.get("note") or _evidence_tree_note(str(entry.get("path")))
    if entry.get("present") is False or not source.exists():
        return {"path": entry["path"], "restored": False, "note": note}
    restore_payload_tree(source, target, copy_file=copy_file)
    return {"path": entry["path"], "restored": True}


def _evidence_tree_note(relative: str) -> str:
    """The explicit non-replay statement for one absent evidence tree."""
    for path, note in EVIDENCE_TREES:
        if path == relative:
            return note
    raise RecipeError(f"unknown evidence tree: {relative}")


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = orjson.loads(path.read_bytes())
    except (OSError, orjson.JSONDecodeError) as exc:
        raise RecipeError(f"invalid manifest: {path}") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") not in (
        _BACKUP_SCHEMA,
        _LEGACY_SCHEMA,
    ):
        raise RecipeError("unsupported backup manifest schema")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise RecipeError("manifest has no entries")
    trees = (
        set(EVIDENCE_TREES) - set(_CLOSE_EVIDENCE_TREES)
        if manifest["schema"] == _LEGACY_SCHEMA
        else EVIDENCE_TREES
    )
    expected = {
        **dict.fromkeys(RECIPE_DATABASES, "database"),
        **dict.fromkeys((relative for relative, _ in trees), "evidence_tree"),
    }
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise RecipeError("malformed manifest entry")
        relative = entry.get("path")
        if (
            not isinstance(relative, str)
            or relative not in expected
            or relative in seen
        ):
            raise RecipeError(f"invalid or duplicate manifest path: {relative!r}")
        if entry.get("kind") != expected[relative]:
            raise RecipeError(f"incorrect manifest kind: {relative}")
        seen.add(relative)
        _validate_entry_identity(entry, relative)
    if expected.keys() != seen:
        # 每版恒写对应清单的全部条目；缺失条目＝manifest 被裁剪，恢复清单
        # 不得随之静默收窄。
        raise RecipeError("required manifest entry missing")
    return manifest


def _recovery_entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Describe the historical v3 boundary without claiming missing evidence."""
    entries = list(manifest["entries"])
    if manifest["schema"] == _LEGACY_SCHEMA:
        entries.extend(
            {
                "kind": "evidence_tree",
                "path": path,
                "present": False,
                "note": f"v3 未纳入恢复清单: {note}",
            }
            for path, note in _CLOSE_EVIDENCE_TREES
        )
    return entries


def _validate_entry_identity(entry: dict[str, Any], relative: str) -> None:
    """Require complete typed identities for each retained object."""
    if entry.get("present") is False:
        if type(entry.get("present")) is not bool:
            raise RecipeError(f"invalid presence flag: {relative}")
        return
    keys = ("sha256", "logical_sha256") if entry["kind"] == "database" else ("sha256",)
    if any(
        not re.fullmatch(r"sha256:[0-9a-f]{64}", str(entry.get(key))) for key in keys
    ):
        raise RecipeError(f"missing or invalid content identity: {relative}")


def _preflight(backup_dir: Path, entries: list[dict[str, Any]]) -> None:
    """Validate every required object before creating any restore target."""
    for entry in entries:
        _preflight_entry(backup_dir, entry)


def _preflight_entry(backup_dir: Path, entry: dict[str, Any]) -> None:
    relative = entry["path"]
    source = backup_dir / relative
    if source.resolve() != backup_dir.resolve() / relative:
        raise RecipeError(f"backup path escapes or follows a symlink: {relative}")
    if entry.get("present") is False:
        # manifest 与备份内容不得静默分歧：标记未备份而备份里确有
        # 该对象（如 manifest 被旧版覆盖）必须响亮失败，否则一个
        # 翻转的标志位就能把「恢复 catalog」变成「带 WARN 通过」。
        if source.exists():
            raise RecipeError(
                f"manifest declares absent but backup contains it: {relative}"
            )
        return
    try:
        if entry["kind"] == "database":
            _verify_backup_database(source, entry, relative)
        elif entry["kind"] == "evidence_tree":
            _verify_backup_tree(source, entry, relative)
    except (SQLiteBackupError, PayloadBackupError) as exc:
        raise RecipeError(f"invalid backup object: {relative}: {exc}") from exc


def _verify_backup_database(source: Path, entry: dict[str, Any], relative: str) -> None:
    if not source.is_file():
        raise RecipeError(f"required backup missing: {relative}")
    report = inspect_database(source)
    if (report.sha256, report.logical_sha256, report.size_bytes) != (
        entry["sha256"],
        entry["logical_sha256"],
        entry.get("size_bytes"),
    ):
        raise RecipeError(f"backup identity mismatch: {relative}")


def _verify_backup_tree(source: Path, entry: dict[str, Any], relative: str) -> None:
    if not source.exists():
        # manifest 记 present:true 而目录丢失＝备份媒体缺对象，
        # 不得冒充「源从未有此树」的不可重放声明。
        raise RecipeError(f"required backup missing: {relative}")
    report = inspect_payload_tree(source)
    if (report.root_sha256, report.file_count) != (
        entry.get("sha256"),
        entry.get("file_count"),
    ):
        raise RecipeError(f"backup identity mismatch: {relative}")


def _missing_database_result(
    relative: str,
    *,
    database: Path,
    in_manifest: bool,
) -> dict[str, Any] | None:
    """缺失库的核对行：None＝在册；FAIL＝必需对象缺失；WARN＝域未初始化."""
    if database.exists():
        return None
    if database.parent.is_dir() or in_manifest:
        # 备份时在册（或域目录存在而库被删）＝必需对象缺失。
        return {"path": relative, "check": "file_present", "status": "FAIL"}
    return {
        "path": relative,
        "check": "file_present",
        "status": "WARN",
        "note": "该域未初始化",
    }


def verify_workstation_state(
    *,
    data_root: Path,
) -> dict[str, Any]:
    """校验恢复结果：完整性＋每域必须可读的业务事实＋在册证据树内容身份."""
    data_root = _require_dir(data_root)
    results: list[dict[str, Any]] = []
    expected = {}
    manifest_entries: list[dict[str, Any]] = []
    manifest_path = data_root / "restore-manifest.json"
    if manifest_path.exists():
        manifest_entries = _recovery_entries(_read_manifest(manifest_path))
        expected = {
            entry["path"]: entry
            for entry in manifest_entries
            if entry["kind"] == "database" and entry.get("present") is not False
        }
    for relative in RECIPE_DATABASES:
        database = data_root / relative
        missing = _missing_database_result(
            relative, database=database, in_manifest=relative in expected
        )
        if missing is not None:
            results.append(missing)
            continue
        try:
            report = inspect_database(database)
        except SQLiteBackupError:
            results.append({"path": relative, "check": "integrity", "status": "FAIL"})
            continue
        if relative in expected:
            matches = report.logical_sha256 == expected[relative]["logical_sha256"]
            results.append(
                {
                    "path": relative,
                    "check": "restored_content",
                    "status": "PASS" if matches else "FAIL",
                }
            )
        results.append(
            {
                "path": relative,
                "check": "integrity",
                "status": "PASS",
                "sha256": report.sha256,
                "tables": len(report.table_row_counts),
            }
        )
    for database_relative, fact_name, query in REQUIRED_FACTS:
        database = data_root / database_relative
        if not database.exists():
            continue  # 缺库已在上方 FAIL
        try:
            with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as connection:
                count = connection.execute(query).fetchone()[0]
        except sqlite3.Error as exc:
            missing_table = "no such table" in str(exc)
            results.append(
                {
                    "path": database_relative,
                    "check": f"fact:{fact_name}",
                    "status": "WARN" if missing_table else "FAIL",
                    "error": str(exc),
                    **({"note": "该域未初始化(无此表)"} if missing_table else {}),
                }
            )
            continue
        if count is None:
            results.append(
                {
                    "path": database_relative,
                    "check": f"fact:{fact_name}",
                    "status": "FAIL",
                    "error": "query returned no row",
                }
            )
            continue
        status = "PASS" if count > 0 else "WARN"
        results.append(
            {
                "path": database_relative,
                "check": f"fact:{fact_name}",
                "status": status,
                "rows": count,
                **({"note": "该域当前无记录"} if count == 0 else {}),
            }
        )
    # #658 批次1C：核对 manifest 在册的全部证据树——present=true 的树必须
    # 存在且内容哈希与备份一致（复用备份侧同一树校验能力）；present=false
    # 按恢复承诺显式报告不可重放。此前 verify 只核对数据库，恢复后
    # payload 树丢失/损坏仍通过（#653 恢复验证漏检反例）。
    results.extend(_verify_evidence_trees(data_root, manifest_entries))
    results.extend(_verify_backtest_report_bindings(data_root))
    results.append(_canonical_verification(data_root))
    results.append(_close_reference_verification(data_root))
    return {
        "results": results,
        "passed": all(row["status"] != "FAIL" for row in results),
    }


def _verify_backtest_report_bindings(data_root: Path) -> list[dict[str, Any]]:
    """Verify relocatable report bindings using the same locator as the product."""
    database = data_root / "metadata/metadata.sqlite"
    if not database.is_file():
        return []
    layout = ArtifactFileLayout(data_root / "strategy-artifacts")
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as conn:
            if (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'strategy_artifact'"
                ).fetchone()
                is None
            ):
                return []
            rows = conn.execute(
                """SELECT run_id, file_path, metadata FROM strategy_artifact
                WHERE artifact_type = 'backtest_report'"""
            ).fetchall()
    except sqlite3.Error as error:
        return [
            {"check": "backtest_report_bindings", "status": "FAIL", "error": str(error)}
        ]
    return [
        _report_binding_result(layout, run_id, file_path, raw)
        for run_id, file_path, raw in rows
    ]


def _report_binding_result(
    layout: ArtifactFileLayout,
    run_id: str,
    file_path: str,
    raw: str,
) -> dict[str, Any]:
    result = {
        "path": "strategy-artifacts",
        "run_id": run_id,
        "check": "backtest_report_bindings",
    }
    try:
        metadata = orjson.loads(raw)
        files = metadata.get("report_files") if isinstance(metadata, dict) else None
        if files is not None and not isinstance(files, dict):
            raise RecipeError("invalid managed report digest map")
        readable = verify_backtest_report_files(layout, run_id, file_path, files or {})
    except (ValueError, OSError, RecipeError) as error:
        return {**result, "status": "FAIL", "error": str(error)}
    if readable:
        return {**result, "status": "PASS"}
    return {
        **result,
        "status": "FAIL" if files is not None else "WARN",
        "note": "已登记的回测报告无法在当前受管根读回",
    }


def _close_reference_verification(data_root: Path) -> dict[str, Any]:
    result = {"path": CLOSE_SESSION_EVIDENCE_PATH, "check": "retained_references"}
    try:
        coverage = _validate_close_references(data_root)
    except RecipeError as error:
        return {**result, "status": "FAIL", "error": str(error)}
    complete = bool(
        (coverage["canonical_versions"] or coverage["fuyao_originals"])
        and not coverage["unreadable_receipts"]
        and not coverage["unavailable_current_witnesses"]
    )
    return {**result, "status": "PASS" if complete else "WARN", **coverage}


def _canonical_verification(data_root: Path) -> dict[str, Any]:
    try:
        versions = _validate_canonical(data_root)
        return {
            "path": "canonical",
            "check": "current_readable",
            "status": "PASS" if versions else "WARN",
            "versions": versions,
        }
    except RecipeError as error:
        return {
            "path": "canonical",
            "check": "current_readable",
            "status": "FAIL",
            "error": str(error),
        }


def _verify_evidence_trees(
    data_root: Path,
    manifest_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """核对 manifest 在册证据树：present=true 存在+哈希；absent 显式不可重放."""
    rows: list[dict[str, Any]] = []
    for entry in manifest_entries:
        if entry.get("kind") != "evidence_tree":
            continue
        relative = entry["path"]
        tree = data_root / relative
        if entry.get("present") is False:
            rows.append(
                {
                    "path": relative,
                    "check": "tree_present",
                    "status": "WARN",
                    "note": entry.get("note") or _evidence_tree_note(relative),
                }
            )
            continue
        if not tree.exists():
            rows.append({"path": relative, "check": "tree_present", "status": "FAIL"})
            continue
        try:
            report = inspect_payload_tree(tree)
        except PayloadBackupError:
            rows.append({"path": relative, "check": "tree_hash", "status": "FAIL"})
            continue
        matches = (report.root_sha256, report.file_count) == (
            entry.get("sha256"),
            entry.get("file_count"),
        )
        rows.append(
            {
                "path": relative,
                "check": "tree_hash",
                "status": "PASS" if matches else "FAIL",
            }
        )
    return rows


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup", help="停写后按清单备份")
    backup.add_argument("--data-root", type=Path, required=True)
    backup.add_argument("--backup-dir", type=Path, required=True)
    backup.add_argument("--clone", action="store_true", help="同一 APFS 卷克隆证据树")
    restore = sub.add_parser("restore", help="恢复到空目标根")
    restore.add_argument("--backup-dir", type=Path, required=True)
    restore.add_argument("--data-root", type=Path, required=True)
    restore.add_argument(
        "--clone", action="store_true", help="同一 APFS 卷克隆已核验的备份"
    )
    verify = sub.add_parser("verify", help="校验恢复结果")
    verify.add_argument("--data-root", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """执行配方子命令, verify 失败时以非零退出."""
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    try:
        if args.command == "backup":
            payload = backup_workstation_state(
                data_root=args.data_root, backup_dir=args.backup_dir, clone=args.clone
            )
        elif args.command == "restore":
            payload = restore_workstation_state(
                backup_dir=args.backup_dir, data_root=args.data_root, clone=args.clone
            )
        else:
            payload = verify_workstation_state(data_root=args.data_root)
    except (RecipeError, SQLiteBackupError, PayloadBackupError) as exc:
        sys.stderr.write(f"FAIL: {exc}\n")
        return 1
    sys.stdout.write(orjson.dumps(payload, option=orjson.OPT_INDENT_2).decode() + "\n")
    if args.command == "verify" and not payload["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
