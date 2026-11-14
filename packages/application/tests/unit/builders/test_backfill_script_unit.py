"""Backfill evidence-script helper regression tests（correctness 复审 R1/R2）."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import orjson
import pytest
from ditto_apps.cli.executor import CLIExecutor

_WORKSPACE_ROOT = Path(__file__).resolve().parents[5]
_SCRIPT = _WORKSPACE_ROOT / "scripts/evidence/research_2014_stock_dividend_backfill.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("stock_dividend_backfill", _SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _fake_executor(rows: int = 0) -> MagicMock:
    executor = MagicMock(spec=CLIExecutor)
    executor.ingest_by_instrument.return_value = {
        "status": "success",
        "row_count": rows,
        "message": "数据摄取成功",
    }
    return executor


@pytest.mark.unit
def test_recheck_uses_recorded_window_not_ambient_end(tmp_path) -> None:
    """R1：复核按 journal 记录端点重调；隔天后置复核不被环境端点过滤掉。"""
    module = _load_script()
    journal = tmp_path / "journal.jsonl"
    journal.write_text(
        orjson.dumps(
            {
                "ticker": "301999.SZ",
                "instrument_id": 301999,
                "start": "1970-06-01",
                "end": "2026-11-14",
                "status": "success",
                "rows": 0,
            }
        ).decode()
        + "\n"
    )
    executor = _fake_executor(rows=0)

    outcomes = module._recheck_journal_empties(journal, executor)

    assert len(outcomes) == 1
    call = executor.ingest_by_instrument.call_args
    assert call.kwargs["start_date"] == "1970-06-01"
    assert call.kwargs["end_date"] == "2026-11-14"
    # 同窗重调两次（首次空触发复核再调一次）。
    assert executor.ingest_by_instrument.call_count == 2
    # 复核记录落 journal 后重跑不再重复复核。
    rerun = module._recheck_journal_empties(journal, executor)
    assert rerun == []


@pytest.mark.unit
def test_journal_recorded_starts_last_wins(tmp_path) -> None:
    """R2：已尝试成员沿用记录窗——最后一条记录的 start 生效。"""
    module = _load_script()
    journal = tmp_path / "journal.jsonl"
    lines = [
        {
            "ticker": "000001.SZ",
            "start": "1970-01-01",
            "end": "2026-11-14",
            "status": "failed",
            "rows": None,
        },
        {
            "ticker": "000001.SZ",
            "start": "1970-03-05",
            "end": "2026-11-14",
            "status": "failed",
            "rows": None,
        },
    ]
    journal.write_text("".join(orjson.dumps(line).decode() + "\n" for line in lines))

    starts = module._journal_recorded_starts(journal)

    assert starts == {"000001.SZ": "1970-03-05"}


@pytest.mark.unit
def test_journal_done_requires_matching_end(tmp_path) -> None:
    """F4：端点漂移后旧 done 记录不再跳过。"""
    module = _load_script()
    journal = tmp_path / "journal.jsonl"
    journal.write_text(
        orjson.dumps(
            {
                "ticker": "000001.SZ",
                "start": "1970-01-02",
                "end": "2026-11-14",
                "status": "success",
                "rows": 111,
            }
        ).decode()
        + "\n"
    )

    assert module._journal_done(journal, "2026-11-14") == {"000001.SZ"}
    assert module._journal_done(journal, "2026-11-15") == set()
