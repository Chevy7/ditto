"""Alert rule preferences contracts and SQLite store on ``workstation.sqlite``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol, runtime_checkable

from ditto_platform.foundation.db.sqlite_handle import open_sqlite_path
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

from ditto_application.exceptions import AppProcessError, AppValidationError

__all__ = [
    "ALERT_PREFERENCES_DDL",
    "DEFAULT_ALERT_PREFERENCES",
    "AlertPreferenceInput",
    "AlertPreferenceRow",
    "AlertPreferencesStorePort",
    "SQLiteAlertPreferencesStore",
    "alert_preferences_for_root",
]

from ditto_platform.foundation.db.workstation import utc_iso_now

ALERT_PREFERENCES_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS alert_preference (
    rule_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
    email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
    cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
    updated_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;
"""


@dataclass(frozen=True, slots=True)
class AlertPreferenceInput:
    """Input payload for persisting one tiered alert rule preference."""

    rule_key: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int


@dataclass(frozen=True, slots=True)
class AlertPreferenceRow:
    """Persisted or default alert rule preference in ``alert_preference``."""

    rule_key: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int
    updated_at: str | None


DEFAULT_ALERT_PREFERENCES: Final[dict[str, AlertPreferenceInput]] = {
    "ops_wave_failure": AlertPreferenceInput(
        rule_key="ops_wave_failure",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_dq_severe": AlertPreferenceInput(
        rule_key="ops_dq_severe",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_backup_failure": AlertPreferenceInput(
        rule_key="ops_backup_failure",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_disk_low_circuit_breaker": AlertPreferenceInput(
        rule_key="ops_disk_low_circuit_breaker",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_intraday_quotes_unavailable": AlertPreferenceInput(
        rule_key="ops_intraday_quotes_unavailable",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_upstream_circuit_open": AlertPreferenceInput(
        rule_key="ops_upstream_circuit_open",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=30,
    ),
    "ops_calendar_hole_detected": AlertPreferenceInput(
        rule_key="ops_calendar_hole_detected",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_historical_tamper_blocked": AlertPreferenceInput(
        rule_key="ops_historical_tamper_blocked",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "decision_wave2_signals_ready": AlertPreferenceInput(
        rule_key="decision_wave2_signals_ready",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_strategy_partial_hold": AlertPreferenceInput(
        rule_key="decision_strategy_partial_hold",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_preopen_auction_anomaly": AlertPreferenceInput(
        rule_key="decision_preopen_auction_anomaly",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_intraday_1r_stop_breach": AlertPreferenceInput(
        rule_key="decision_intraday_1r_stop_breach",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_watchlist_entry_breakout": AlertPreferenceInput(
        rule_key="decision_watchlist_entry_breakout",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_upcoming_corporate_events_3d": AlertPreferenceInput(
        rule_key="decision_upcoming_corporate_events_3d",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
}


@runtime_checkable
class AlertPreferencesStorePort(Protocol):
    """Port for reading and persisting Q11 alert rule preferences."""

    def get_alert_preference(self, rule_key: str) -> AlertPreferenceRow | None:
        """Return effective preference for one alert rule key."""
        ...

    def list_alert_preferences(self) -> list[AlertPreferenceRow]:
        """Return all effective alert preferences in canonical order."""
        ...

    def upsert_alert_preferences(
        self,
        items: Sequence[AlertPreferenceInput],
    ) -> list[AlertPreferenceRow]:
        """Atomically persist one or more alert preference overrides."""
        ...


def _now_iso() -> str:
    return utc_iso_now()


def _row_to_alert_preference(
    row: sqlite3.Row | Mapping[str, Any],
) -> AlertPreferenceRow:
    return AlertPreferenceRow(
        rule_key=str(row["rule_key"]),
        enabled=bool(row["enabled"]),
        macos_enabled=bool(row["macos_enabled"]),
        email_enabled=bool(row["email_enabled"]),
        cooldown_minutes=int(row["cooldown_minutes"]),
        updated_at=str(row["updated_at"]) if row["updated_at"] is not None else None,
    )


class SQLiteAlertPreferencesStore:
    """SQLitePool- or Path-backed alert preferences store on ``workstation.sqlite``."""

    def __init__(self, target: SQLitePool | Path) -> None:
        if isinstance(target, Path):
            self._pool: SQLitePool | None = None
            self._db_path: Path | None = target.expanduser()
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self.init_schema()
        else:
            self._pool = target
            self._db_path = None

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            msg = "SQLiteAlertPreferencesStore missing pool and db_path"
            raise AppProcessError(msg)
        with open_sqlite_path(
            self._db_path, readonly=readonly, synchronous="FULL"
        ) as conn:
            yield conn

    @contextmanager
    def _write_transaction(self) -> Generator[sqlite3.Connection]:
        with self._connection(readonly=False) as conn:
            started = False
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                started = True
            try:
                yield conn
            except BaseException:
                if started and conn.in_transaction:
                    conn.rollback()
                raise
            else:
                if started and conn.in_transaction:
                    conn.commit()

    def init_schema(self) -> None:
        """Ensure ``alert_preference`` table exists on the bound workstation DB."""
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(ALERT_PREFERENCES_DDL)
            client.commit()
            return
        if self._db_path is None:
            msg = "SQLiteAlertPreferencesStore missing pool and db_path"
            raise AppProcessError(msg)
        with open_sqlite_path(self._db_path, synchronous="FULL") as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.executescript(ALERT_PREFERENCES_DDL)
            conn.commit()

    def get_alert_preference(self, rule_key: str) -> AlertPreferenceRow | None:
        """Return effective alert preference (persisted override or Q11 default)."""
        cleaned_key = rule_key.strip()
        if not cleaned_key:
            return None
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT rule_key, enabled, macos_enabled, email_enabled,
                       cooldown_minutes, updated_at
                FROM alert_preference
                WHERE rule_key = ?
                """,
                (cleaned_key,),
            ).fetchone()
        if row is not None:
            return _row_to_alert_preference(row)
        default = DEFAULT_ALERT_PREFERENCES.get(cleaned_key)
        if default is None:
            return None
        return AlertPreferenceRow(
            rule_key=default.rule_key,
            enabled=default.enabled,
            macos_enabled=default.macos_enabled,
            email_enabled=default.email_enabled,
            cooldown_minutes=default.cooldown_minutes,
            updated_at=None,
        )

    def list_alert_preferences(self) -> list[AlertPreferenceRow]:
        """Return all alert preferences overlaying persisted rows onto Q11 defaults."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT rule_key, enabled, macos_enabled, email_enabled,
                       cooldown_minutes, updated_at
                FROM alert_preference
                ORDER BY rule_key ASC
                """
            ).fetchall()
        persisted = {str(r["rule_key"]): _row_to_alert_preference(r) for r in rows}
        ordered: list[AlertPreferenceRow] = []
        for key, default in DEFAULT_ALERT_PREFERENCES.items():
            if key in persisted:
                ordered.append(persisted.pop(key))
            else:
                ordered.append(
                    AlertPreferenceRow(
                        rule_key=default.rule_key,
                        enabled=default.enabled,
                        macos_enabled=default.macos_enabled,
                        email_enabled=default.email_enabled,
                        cooldown_minutes=default.cooldown_minutes,
                        updated_at=None,
                    )
                )
        for extra_key in sorted(persisted):
            ordered.append(persisted[extra_key])
        return ordered

    def upsert_alert_preferences(
        self,
        items: Sequence[AlertPreferenceInput],
    ) -> list[AlertPreferenceRow]:
        """Atomically persist one or more alert rule preferences."""
        if not items:
            return []
        now = _now_iso()
        validated: list[tuple[str, int, int, int, int, str]] = []
        keys_in_order: list[str] = []
        for item in items:
            key = item.rule_key.strip()
            if not key:
                msg = "alert preference rule_key must be non-empty"
                raise AppValidationError(msg)
            if item.cooldown_minutes < 0:
                msg = (
                    f"cooldown_minutes must be >= 0 for {key!r}, "
                    f"got {item.cooldown_minutes}"
                )
                raise AppValidationError(msg)
            keys_in_order.append(key)
            validated.append(
                (
                    key,
                    1 if item.enabled else 0,
                    1 if item.macos_enabled else 0,
                    1 if item.email_enabled else 0,
                    int(item.cooldown_minutes),
                    now,
                )
            )
        with self._write_transaction() as conn:
            conn.executemany(
                """
                INSERT INTO alert_preference (
                    rule_key, enabled, macos_enabled, email_enabled,
                    cooldown_minutes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_key) DO UPDATE SET
                    enabled = excluded.enabled,
                    macos_enabled = excluded.macos_enabled,
                    email_enabled = excluded.email_enabled,
                    cooldown_minutes = excluded.cooldown_minutes,
                    updated_at = excluded.updated_at
                """,
                validated,
            )
            fetched = conn.execute(
                """
                SELECT rule_key, enabled, macos_enabled, email_enabled,
                       cooldown_minutes, updated_at
                FROM alert_preference
                WHERE rule_key IN (SELECT value FROM json_each(?))
                """,
                (json.dumps(list(dict.fromkeys(keys_in_order))),),
            ).fetchall()
        by_key = {str(r["rule_key"]): _row_to_alert_preference(r) for r in fetched}
        return [by_key[key] for key in dict.fromkeys(keys_in_order) if key in by_key]


def alert_preferences_for_root(state_root: Path) -> SQLiteAlertPreferencesStore:
    """Open the RPO=0 alert preferences store under ``workstation.sqlite``."""
    return SQLiteAlertPreferencesStore(
        state_root.expanduser() / "workstation" / "workstation.sqlite"
    )
