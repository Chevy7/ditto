"""Adapters shared by the nightly deployment and the explicit data-only command."""

from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from prefect import flow, task

from ditto_apps.jobs.flows.daily import resolve_trade_date
from ditto_apps.jobs.flows.materialization import daily_materialization_flow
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
def closed_a_share_history_flow(trade_date: str = "") -> dict[str, object]:
    """Use the scheduled China session and materialize only its pinned release."""
    trade_date = resolve_trade_date(trade_date)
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
