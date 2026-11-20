"""Adapters shared by the nightly deployment and the explicit data-only command."""

from datetime import date

from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from prefect import flow, task

from ditto_apps.jobs.close_session import (
    close_needs_followup,
    nightly_close_guard,
    run_close_deadline,
    run_close_session,
)
from ditto_apps.jobs.flows.daily import daily_ingestion_flow, resolve_trade_date
from ditto_apps.jobs.flows.materialization import daily_materialization_flow
from ditto_apps.models.close_session import ClosePublicationReceipt
from ditto_apps.registry.contexts.ingestion import advance_closed_a_share_history


def run_closed_history_publication(trade_date: str) -> dict[str, str]:
    """Publish through a closed trading session in the configured state root."""
    version_id = advance_closed_a_share_history(trade_date)
    if version_id is None:
        return {"trade_date": trade_date, "status": "skipped", "reason": "非交易日"}
    return {
        "trade_date": trade_date,
        "data_version_id": version_id,
        "status": "completed",
    }


publish_closed_history = task(
    name="publish-closed-a-share-history",
    retries=2,
    retry_delay_seconds=300,
)(run_closed_history_publication)


@flow(
    name="closed-a-share-history",
    description="纯 A 股盘后采集、规范发布与因子物化",
    persist_result=True,
)
def closed_a_share_history_flow(
    trade_date: str = "", *, evidence_driven: bool = False
) -> dict[str, object]:
    """Use the scheduled China session and materialize only its pinned release."""
    trade_date = resolve_trade_date(trade_date)
    if evidence_driven:
        return run_close_session(date.fromisoformat(trade_date)).model_dump(mode="json")
    publication = publish_closed_history(trade_date)
    if publication["status"] == "skipped":
        return dict(publication)
    return {
        **publication,
        "materialization": daily_materialization_flow(
            trade_date=trade_date,
            data_version_id=publication["data_version_id"],
            scope_key=FULL_A_SHARE_HISTORY,
        ),
    }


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


@flow(name="nightly-close", persist_result=True)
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
        initial = closed_a_share_history_flow(trade_date, evidence_driven=True)
        publication = (
            repair_close_session_flow(trade_date)
            if close_needs_followup(ClosePublicationReceipt.model_validate(initial))
            else initial
        )
    return {
        "trade_date": trade_date,
        "status": publication["status"],
        "ingestion_state": ingestion.name,
        "initial_publication": initial,
        "publication": publication,
    }
