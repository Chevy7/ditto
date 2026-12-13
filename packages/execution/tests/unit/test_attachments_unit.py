"""Security unit tests for SafeAttachmentStore (whitelist, size, path, symlink)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from ditto_execution.storage.attachments import (
    MAX_ATTACHMENT_BYTES,
    AttachmentValidationError,
    SafeAttachmentStore,
)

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
