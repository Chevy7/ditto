"""Adapters shared by the nightly deployment and the explicit data-only command."""

from datetime import date
from os import getenv

from ditto_application.processes.ingestion.prepare_etf_chart_history import (
    PrepareEtfChartHistory,
)
from ditto_application.processes.ingestion.prepare_financial_statements import (
    PrepareFinancialStatements,
)
from prefect import flow

from ditto_apps.jobs.close_session import (
    close_needs_followup,
    nightly_close_guard,
    run_close_deadline,
    run_close_session,
)
from ditto_apps.jobs.flows.daily import daily_ingestion_flow, resolve_trade_date
from ditto_apps.models.close_session import ClosePublicationReceipt
from ditto_apps.registry.container import make_app_container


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
    return run_close_deadline(resolve_trade_date(""), morning=morning)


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
