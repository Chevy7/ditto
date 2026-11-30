"""Supervise the close entrypoints from outside Prefect."""

import argparse
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from time import sleep
from zoneinfo import ZoneInfo

import httpx
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_platform.foundation import FileLockManager, logger
from prefect.client.orchestration import get_client
from prefect.exceptions import ObjectNotFound
from prefect.settings import (
    PREFECT_API_REQUEST_TIMEOUT,
    PREFECT_API_URL,
    temporary_settings,
)

from ditto_apps.config.runtime import configured_cache_root, configured_state_root
from ditto_apps.jobs.close_mail import read_close_alert_mail
from ditto_apps.jobs.close_session import CloseSessionEvidence
from ditto_apps.jobs.flows.close_alerts import (
    NIGHTLY_CLOSE,
    api_ready,
    nightly_scheduled_at,
    recover_nightly_run,
    send_close_alert,
    worker_recent,
)
from ditto_apps.models.close_session import CloseScheduleEvidence
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.ingestion import CLOSE_SESSION_EVIDENCE_PATH

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_WORK_POOL = "ditto-data-pool"
_MAX_PORT = 65535


@dataclass
class CloseWatchdog:
    """One host process owns restart attempts in the configured runtime."""

    checkout: Path
    cache: Path
    api_port: int
    prefect_port: int
    notify: bool
    children: dict[str, subprocess.Popen[bytes]] = field(
        default_factory=dict, init=False
    )

    def tick(self, now: datetime) -> CloseScheduleEvidence | None:
        """Restore disconnected processes, then check the original business day."""
        api_origin = f"http://127.0.0.1:{self.api_port}"
        api_ok = api_ready(api_origin)
        if not api_ok and not _listening(self.api_port):
            self._start(
                "api",
                [
                    sys.executable,
                    "-m",
                    "ditto_apps.server",
                    "ditto_apps.main:app",
                    "--interface",
                    "asgi",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(self.api_port),
                ],
            )
        prefect_ok = _prefect_ready(self.prefect_port)
        if not prefect_ok and not _listening(self.prefect_port):
            self._start(
                "prefect", [str(self.checkout / "scripts/start-prefect-server.sh")]
            )
        worker_ok = prefect_ok and self._ensure_worker(now)
        day = _watch_day(now)
        if day is None:
            return None

        root = configured_state_root()
        if root is None or not root.is_absolute():
            raise ValueError("DITTO_STATE_ROOT must be an absolute path")
        store = CloseSessionEvidence(root / CLOSE_SESSION_EVIDENCE_PATH)
        calendar = _calendar_status(day)
        if calendar == "closed":
            return None

        issues = tuple(
            reason
            for ready, reason in (
                (calendar == "open", "NIGHTLY_CALENDAR_MISSING"),
                (prefect_ok, "PREFECT_UNREACHABLE"),
                (worker_ok or not prefect_ok, "NIGHTLY_WORKER_POLL_MISSING"),
                (api_ok, "FORMAL_API_NOT_READY"),
            )
            if not ready
        )
        with store.lock(day, lane="watch"):
            return self._record(
                store, day, now, issues, can_recover=prefect_ok and calendar == "open"
            )

    def _record(
        self,
        store: CloseSessionEvidence,
        day: date,
        now: datetime,
        issues: tuple[str, ...],
        *,
        can_recover: bool,
    ) -> CloseScheduleEvidence:
        scheduled = nightly_scheduled_at(day)
        prior = store.read_schedule(day)
        observation = CloseScheduleEvidence(
            scheduled_at=scheduled,
            checked_at=now,
            status="blocked",
        )
        if can_recover:
            try:
                with get_client(sync_client=True) as client:
                    observation = recover_nightly_run(client, day, now)
            except (httpx.HTTPError, OSError):
                issues += ("PREFECT_UNREACHABLE",)
        observation.issues = tuple(dict.fromkeys((*observation.issues, *issues)))
        store.record_schedule(day, observation)

        if (
            prior is None
            or prior.issues != observation.issues
            or prior.status != observation.status
            or prior.flow_run_id != observation.flow_run_id
        ):
            logger.info(
                "Close host observation",
                event="close_host_observation",
                trade_date=day.isoformat(),
                **observation.model_dump(mode="json"),
            )
        if self.notify and now >= scheduled:
            actionable = tuple(
                issue
                for issue in observation.issues
                if issue != "NIGHTLY_AWAITING_NEAR_WINDOW_REPAIR"
            )
            if actionable:
                send_close_alert(day, "preflight_failed", actionable)
            elif (
                not observation.issues
                and (
                    alert := read_close_alert_mail(store.root, day, "preflight_failed")
                )
                is not None
                and alert.status == "smtp_accepted"
            ):
                send_close_alert(day, "preflight_recovered", ())
        return store.read_schedule(day) or observation

    def _ensure_worker(self, now: datetime) -> bool:
        try:
            with get_client(sync_client=True) as client:
                try:
                    deployment = client.read_deployment_by_name(NIGHTLY_CLOSE)
                except ObjectNotFound:
                    return False
                if deployment.work_pool_name != _WORK_POOL:
                    return False
                worker = self.children.get("worker")
                if (worker is None or worker.poll() is None) and worker_recent(
                    client, _WORK_POOL, now
                ):
                    return True
        except (httpx.HTTPError, OSError):
            return False
        self._start("worker", [str(self.checkout / "scripts/start-prefect-worker.sh")])
        return False

    def _start(self, name: str, command: list[str]) -> None:
        if (process := self.children.get(name)) is not None and process.poll() is None:
            return
        path = self.cache / "close-watch" / f"{name}.log"
        argv = (
            command
            if name == "worker"
            else [
                sys.executable,
                "-m",
                "ditto_apps.scripts.bounded_output",
                "--log",
                str(path),
                "--",
                *command,
            ]
        )
        environment = {**os.environ, "DITTO_SKIP_WORKER_DOTENV": "1"}
        if name == "worker":
            # The existing worker launcher derives all three identities together.
            environment["DITTO_EXPECTED_WORKER_SHA"] = environment["DITTO_GIT_SHA"]
            for key in (
                "DITTO_GIT_SHA",
                "DITTO_RESEARCH_CODE_VERSION",
                "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH",
            ):
                environment.pop(key, None)
        self.children[name] = subprocess.Popen(  # noqa: S603 - fixed launchers, no shell
            argv,
            cwd=self.checkout,
            stdin=subprocess.DEVNULL,
            env=environment,
        )

    def stop(self) -> None:
        """Terminate only processes started by this watcher."""
        for process in self.children.values():
            if process.poll() is None:
                process.terminate()
        for process in self.children.values():
            process.wait(timeout=15)


def _watch_day(now: datetime) -> date | None:
    local = now.astimezone(_SHANGHAI)
    if local.time() >= time(21, 45):
        return local.date()
    if local.time() < time(2, 30):
        return local.date() - timedelta(days=1)
    return None


def _calendar_status(day: date) -> str:
    try:
        container = make_app_container(read_only_metadata=True)
        try:
            return container.get(MetadataQueryFacade).calendar_status(day.isoformat())
        finally:
            container.close()
    except sqlite3.OperationalError:
        return "missing"


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _prefect_ready(port: int) -> bool:
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            return client.get(f"http://127.0.0.1:{port}/api/health").is_success
    except httpx.HTTPError:
        return False


def _validate_checkout(checkout: Path, parser: argparse.ArgumentParser) -> None:
    if not (checkout / "scripts/start-prefect-worker.sh").is_file():
        parser.error("Missing worker launcher in --checkout")
    expected = os.getenv("DITTO_GIT_SHA", "")
    if re.fullmatch(r"[a-f0-9]{40}", expected) is None:
        parser.error("DITTO_GIT_SHA must be the full deployed Git SHA")
    git = shutil.which("git")
    if git is None:
        parser.error("Git is required to verify --checkout")
    candidate = subprocess.run(  # noqa: S603 - fixed Git args and explicit checkout
        [git, "rev-parse", "--verify", "HEAD"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if candidate.returncode or candidate.stdout.strip() != expected:
        parser.error("DITTO_GIT_SHA must match --checkout HEAD")


def main() -> None:
    """Run under the workstation launcher with explicit, isolated runtime paths."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--api-port", type=int, required=True)
    parser.add_argument("--prefect-port", type=int, required=True)
    parser.add_argument("--notify", action="store_true")
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    cache = configured_cache_root()
    if cache is None or not cache.is_absolute():
        parser.error("DITTO_CACHE_ROOT must be an absolute path")
    state = configured_state_root()
    if state is None or not state.is_absolute():
        parser.error("DITTO_STATE_ROOT must be an absolute path")
    _validate_checkout(checkout, parser)
    if (
        not all(0 < port <= _MAX_PORT for port in (args.api_port, args.prefect_port))
        or args.api_port == args.prefect_port
    ):
        parser.error("API and Prefect require different loopback ports")
    os.environ["PREFECT_API_URL"] = f"http://127.0.0.1:{args.prefect_port}/api"
    os.environ["DITTO_PREFECT_PORT"] = str(args.prefect_port)
    watcher = CloseWatchdog(
        checkout, cache, args.api_port, args.prefect_port, args.notify
    )
    with (
        FileLockManager(cache / "close-watch").acquire("watchdog", timeout=0),
        temporary_settings(
            updates={
                PREFECT_API_URL: os.environ["PREFECT_API_URL"],
                PREFECT_API_REQUEST_TIMEOUT: 5,
            }
        ),
    ):

        def stop(_signal: int, _frame: object) -> None:
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, stop)
        try:
            while True:
                try:
                    watcher.tick(datetime.now(_SHANGHAI))
                except (OSError, ValueError) as error:
                    logger.error("Close watch check failed", reason=str(error))
                sleep(30)
        except KeyboardInterrupt:
            pass
        finally:
            watcher.stop()


if __name__ == "__main__":
    main()
