"""Security tests for SafeAttachmentStore & SQLite ledger Hypothesis roundtrip."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from ditto_execution.storage.attachments import (
    MAX_ATTACHMENT_BYTES,
    AttachmentValidationError,
    SafeAttachmentStore,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    decompose_cash_flow,
)
from hypothesis import given, settings
from hypothesis import strategies as st

_VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_VALID_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
_VALID_WEBP = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 24
_BASE_TS = datetime(2026, 3, 10, 9, 30, tzinfo=UTC)


def test_safe_attachment_store_accepts_whitelisted_types_and_returns_relative_path(
    tmp_path: Path,
) -> None:
    """PNG/JPG/WEBP/MD persist under <state_root>/attachments/YYYY/MM/<uuid>.<ext>."""
    store = SafeAttachmentStore(state_root=tmp_path)
    now = datetime(2026, 6, 15, 10, 0, tzinfo=UTC)

    rec_png = store.save(filename="chart.PNG", content=_VALID_PNG, now=now)
    rec_jpg = store.save(
        filename="entry.jpg",
        content=_VALID_JPEG,
        existing_refs=(rec_png.relative_path,),
        now=now,
    )
    rec_md = store.save(
        filename="review-note.md",
        content="# ICT FVG 复盘\n严格止损 1R".encode(),
        existing_refs=(rec_png.relative_path, rec_jpg.relative_path),
        now=now,
    )
    rec_webp = store.save(filename="wyckoff.webp", content=_VALID_WEBP, now=now)

    for rec in (rec_png, rec_jpg, rec_md, rec_webp):
        assert rec.relative_path.startswith("2026/06/")
        assert not rec.relative_path.startswith("/")
        resolved = store.resolve_safe_path(rec.relative_path)
        assert resolved.is_file()
        assert resolved.is_relative_to(store.attachments_root)
    assert store.read_bytes(rec_png.relative_path) == _VALID_PNG
    assert store.validate_refs(
        (rec_png.relative_path, rec_jpg.relative_path, rec_md.relative_path),
        require_exists=True,
    ) == (rec_png.relative_path, rec_jpg.relative_path, rec_md.relative_path)


def test_safe_attachment_store_rejects_traversal_symlink_bad_ext_spoof_size_and_count(
    tmp_path: Path,
) -> None:
    """All security invariants fail closed with AttachmentValidationError."""
    store = SafeAttachmentStore(state_root=tmp_path)

    # 1. Path traversal / separators in filename
    for bad_name in (
        "../escape.png",
        "/etc/passwd.png",
        "sub/a.png",
        "a\\b.png",
        "noext",
    ):
        with pytest.raises(AttachmentValidationError):
            store.save(filename=bad_name, content=_VALID_PNG)

    # 2. Disallowed extensions (.exe, .html, .svg, .pdf)
    for bad_ext in ("payload.exe", "xss.html", "vector.svg", "doc.pdf"):
        with pytest.raises(AttachmentValidationError, match="unsupported attachment"):
            store.save(filename=bad_ext, content=b"hello")

    # 3. Spoofed magic bytes (plain text disguised as PNG/JPEG/WEBP)
    with pytest.raises(AttachmentValidationError, match="magic"):
        store.save(filename="fake.png", content=b"<html>not a png</html>")
    with pytest.raises(AttachmentValidationError, match="magic"):
        store.save(filename="fake.jpg", content=b"not jpeg")
    with pytest.raises(AttachmentValidationError, match=r"magic|WEBP|RIFF"):
        store.save(filename="fake.webp", content=b"RIFF0000XXXX")
    with pytest.raises(AttachmentValidationError, match="UTF-8"):
        store.save(filename="bad.md", content=b"\xff\xfe\xfd")

    # 4. Empty or > 5 MiB payload
    with pytest.raises(AttachmentValidationError, match="empty"):
        store.save(filename="empty.md", content=b"")
    with pytest.raises(
        AttachmentValidationError, match=r"size|limit|exceeds|MiB|bytes"
    ):
        store.save(
            filename="huge.png",
            content=_VALID_PNG + b"\x00" * (MAX_ATTACHMENT_BYTES + 1),
        )

    # 5. Exceeding 3 attachments per event
    with pytest.raises(AttachmentValidationError, match=r"3|maximum|limit|at most"):
        store.save(
            filename="fourth.png",
            content=_VALID_PNG,
            existing_refs=("2026/06/a.png", "2026/06/b.png", "2026/06/c.png"),
        )

    # 6. resolve_safe_path rejects traversal, absolute paths, and escaping symlinks
    for bad_ref in (
        "../outside.png",
        "/etc/passwd",
        "2026/../../etc/passwd",
        "2026\\06\\a.png",
    ):
        with pytest.raises(AttachmentValidationError):
            store.resolve_safe_path(bad_ref, require_exists=False)

    outside_file = tmp_path / "secret.png"
    outside_file.write_bytes(_VALID_PNG)
    evil_dir = store.attachments_root / "2026" / "06"
    evil_dir.mkdir(parents=True, exist_ok=True)
    evil_link = evil_dir / "escape.png"
    evil_link.symlink_to(outside_file)
    with pytest.raises(AttachmentValidationError, match=r"symlink|escapes"):
        store.resolve_safe_path("2026/06/escape.png")


@settings(max_examples=15, deadline=None)
@given(
    opening=st.integers(min_value=50_000, max_value=300_000),
    buy_lots=st.integers(min_value=1, max_value=8),
    buy_price=st.integers(min_value=10, max_value=40),
    sell_lots=st.integers(min_value=1, max_value=4),
    sell_price=st.integers(min_value=10, max_value=50),
)
def test_sqlite_ledger_persistence_reopen_matches_memory_ledger_hash(
    tmp_path_factory: pytest.TempPathFactory,
    opening: int,
    buy_lots: int,
    buy_price: int,
    sell_lots: int,
    sell_price: int,
) -> None:
    """SQLite persistence + reopen replay yields identical ledger_hash and snapshot."""
    db_path = tmp_path_factory.mktemp("ledger-prop") / "trading.sqlite"
    account = AccountDefinition(
        account_id="manual-sqlite-prop",
        kind=AccountKind.MANUAL,
        name="SQLite Roundtrip",
        opened_at=_BASE_TS,
    )
    qty_buy = Decimal(buy_lots * 100)
    px_buy = Decimal(buy_price)
    qty_sell = Decimal(min(buy_lots, sell_lots) * 100)
    px_sell = Decimal(sell_price)

    e1 = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id="e-open",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-03-10",
            settlement_date="2026-03-10",
            recorded_at=_BASE_TS,
            idempotency_key="k-open",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            gross_amount=Decimal(opening),
            net_cash=Decimal(opening),
        ),
    )
    e2 = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id="e-buy",
            event_type=AccountEventType.BUY,
            trade_date="2026-03-11",
            settlement_date="2026-03-12",
            recorded_at=_BASE_TS + timedelta(days=1),
            idempotency_key="k-buy",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(1001),
            quantity=qty_buy,
            price=px_buy,
            gross_amount=qty_buy * px_buy,
            fees=Decimal("5"),
            net_cash=-(qty_buy * px_buy + Decimal("5")),
            planned_entry=px_buy,
            planned_stop=px_buy - Decimal("1"),
            planned_target=px_buy + Decimal("3"),
            risk_1r=qty_buy,
            tags=("ICT_FVG", "PA_BOS_Retest"),
            signal_id="sig-1001",
            attachment_refs=("attachments/2026/03/sample.png",),
        ),
    )
    e3 = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id="e-sell",
            event_type=AccountEventType.SELL,
            trade_date="2026-03-13",
            settlement_date="2026-03-13",
            recorded_at=_BASE_TS + timedelta(days=3),
            idempotency_key="k-sell",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(1001),
            quantity=qty_sell,
            price=px_sell,
            gross_amount=qty_sell * px_sell,
            fees=Decimal("5"),
            tax=Decimal("2"),
            net_cash=qty_sell * px_sell - Decimal("7"),
        ),
    )

    journal_write = SqliteAccountEventJournal(str(db_path))
    try:
        journal_write.create_account(account)
        journal_write.append_many((e1, e2, e3))
    finally:
        journal_write.close()

    # Reopen a fresh SQLite handle and verify exact replay + zero BLOB columns
    journal_read = SqliteAccountEventJournal(str(db_path))
    try:
        reloaded = journal_read.list_events(account.account_id)
    finally:
        journal_read.close()
    assert reloaded == (e1, e2, e3)
    assert reloaded[1].risk_1r == qty_buy
    assert reloaded[1].tags == ("ICT_FVG", "PA_BOS_Retest")
    assert reloaded[1].signal_id == "sig-1001"

    rebuilder = AccountLedgerRebuilder()
    mem_snap = rebuilder.rebuild(
        account=account, events=(e1, e2, e3), as_of="2026-03-15"
    )
    disk_snap = rebuilder.rebuild(account=account, events=reloaded, as_of="2026-03-15")
    assert disk_snap.ledger_hash == mem_snap.ledger_hash
    assert disk_snap.cash == mem_snap.cash
    assert disk_snap.positions == mem_snap.positions
    assert disk_snap.realized_pnl == mem_snap.realized_pnl
    assert decompose_cash_flow(reloaded, disk_snap).reconciles is True

    # Verify zero BLOB columns exist in account_journal_events
    with sqlite3.connect(db_path) as conn:
        cols = conn.execute("PRAGMA table_info(account_journal_events)").fetchall()
        assert all("BLOB" not in str(col[2]).upper() for col in cols)
