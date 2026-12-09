"""Adapters shared by the nightly deployment and the explicit data-only command."""

from datetime import UTC, date, datetime
from os import getenv
from time import sleep
from zoneinfo import ZoneInfo

from ditto_application.processes.ingestion.prepare_etf_chart_history import (
    PrepareEtfChartHistory,
)
from ditto_application.processes.ingestion.prepare_financial_statements import (
    PrepareFinancialStatements,
)
from prefect import flow
from prefect.runtime import flow_run

from ditto_apps.jobs.close_session import (
    close_needs_followup,
    close_publication_enabled,
    nightly_close_guard,
    run_close_deadline,
    run_close_session,
)
from ditto_apps.jobs.flows.daily import daily_ingestion_flow, resolve_trade_date
from ditto_apps.models.close_session import ClosePublicationReceipt
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.ingestion import resolve_previous_close


@flow(
    name="closed-a-share-history",
    description="纯 A 股盘后采集、规范发布与因子物化",
    persist_result=True,
)
def closed_a_share_history_flow(trade_date: str) -> dict[str, object]:
    """Publish the parent flow's exact target using its completed source evidence."""
    return run_close_session(date.fromisoformat(trade_date)).model_dump(mode="json")


@flow(name="close-session-deadline", persist_result=True)
def close_session_deadline_flow(morning: bool = False) -> list[dict[str, object]]:
    """Check the original business day at the scheduled Shanghai deadline."""
    try:
        planned = flow_run.scheduled_start_time
    except Exception:
        planned = None
    if planned is None:
        day = date.fromisoformat(resolve_trade_date(""))
    else:
        # Prefect can start just ahead of the deadline. Record the actual check time.
        while (remaining := (planned - datetime.now(UTC)).total_seconds()) > 0:
            sleep(remaining)
        day = planned.astimezone(ZoneInfo("Asia/Shanghai")).date()
    outcomes = run_close_deadline(day.isoformat(), morning=morning)
    if morning and close_publication_enabled():
        _publish_previous_chart(day)
    return outcomes


def _publish_previous_chart(scheduled_day: date) -> None:
    """Publish the ETF chart through the previous close when it is behind."""
    container = make_app_container(read_only_metadata=True)
    try:
        chart = container.get(PrepareEtfChartHistory)
        through = resolve_previous_close(container, scheduled_day)
        covered = chart.published_through()
        if covered is None or covered < through:
            chart.run(through)
    finally:
        container.close()


@flow(name="repair-close-session", persist_result=True)
def repair_close_session_flow(trade_date: str) -> dict[str, object]:
    """Retry today's eligible gaps once and re-evaluate the publication."""
    return run_close_session(
        date.fromisoformat(trade_date), repair_attempts=3
    ).model_dump(mode="json")


@flow(name="nightly-close", persist_result=True, version=getenv("DITTO_GIT_SHA"))
def nightly_close_flow(trade_date: str = "") -> dict[str, object]:
    """Run each close stage after its predecessor reaches a terminal state."""
    trade_date = resolve_trade_date(trade_date)
    with nightly_close_guard(date.fromisoformat(trade_date)) as acquired:
        if not acquired:
            return {
                "trade_date": trade_date,
                "status": "waiting",
                "reason": "CLOSE_ALREADY_RUNNING",
            }
        ingestion = daily_ingestion_flow(trade_date, return_state=True)
        if not (ingestion.is_completed() or ingestion.is_failed()):
            raise RuntimeError(f"daily ingestion ended in {ingestion.name}")
        initial = closed_a_share_history_flow(trade_date)
        publication = (
            repair_close_session_flow(trade_date)
            if close_needs_followup(ClosePublicationReceipt.model_validate(initial))
            else initial
        )
        container = make_app_container(read_only_metadata=True)
        try:
            chart_version = (
                container.get(PrepareEtfChartHistory).run(
                    date.fromisoformat(trade_date)
                )
                if publication.get("etf_data_version_id")
                else None
            )
            statements_version = container.get(PrepareFinancialStatements).run()
        finally:
            container.close()
    return {
        "trade_date": trade_date,
        "status": publication["status"],
        "ingestion_state": ingestion.name,
        "initial_publication": initial,
        "publication": publication,
        "etf_chart_data_version_id": chart_version,
        "financial_statement_data_version_id": statements_version,
    }
