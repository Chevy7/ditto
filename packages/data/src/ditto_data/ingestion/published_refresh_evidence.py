"""发布后补取的不可变本地观察记录。"""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import cast

import orjson
from ditto_platform.foundation import FileLockManager
from ditto_platform.foundation.util.io import atomic_bytes_write


class PublishedRefreshEvidenceStore:
    """内容寻址保留每次结果，迟到成功不能覆盖早先截止失败。"""

    def __init__(self, root: Path) -> None:
        self._root = root

    def read_margin(self, day: date, phase: str) -> dict[str, object] | None:
        """Read the original observation for a scheduled margin window."""
        try:
            report = orjson.loads(self._margin_path(day, phase).read_bytes())
        except FileNotFoundError:
            return None
        payload = cast(dict[str, object], report)
        if (
            not isinstance(report, dict)
            or payload.get("scheduled_day") != day.isoformat()
            or payload.get("phase") != phase
        ):
            raise ValueError("margin refresh receipt has the wrong session or phase")
        return payload

    @contextmanager
    def lock_margin(self, day: date, phase: str) -> Generator[None]:
        """Serialize duplicate scheduled refreshes for a business session."""
        with FileLockManager(self._root / "locks").acquire(f"margin-{day}-{phase}"):
            yield

    def record_margin(
        self, day: date, phase: str, report: dict[str, object]
    ) -> dict[str, object]:
        """Persist the initial outcome and return its serialized representation."""
        payload = orjson.dumps(report)
        atomic_bytes_write(payload, self._margin_path(day, phase))
        return cast(dict[str, object], orjson.loads(payload))

    def _margin_path(self, day: date, phase: str) -> Path:
        if phase not in {"first_fetch", "evening"}:
            raise ValueError("unsupported margin refresh phase")
        return self._root / "margin-scheduled" / day.isoformat() / f"{phase}.json"

    def record(self, scope: str, report: dict[str, object]) -> None:
        """仅接收两个既定发布检查的记录。"""
        if scope not in {"margin", "fred"}:
            raise ValueError("unsupported published refresh evidence scope")
        payload = orjson.dumps(report, option=orjson.OPT_SORT_KEYS)
        atomic_bytes_write(
            payload, self._root / scope / f"{sha256(payload).hexdigest()}.json"
        )
