"""CMP-07 isolated live-fixture acceptance evidence."""

from __future__ import annotations

import runpy
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlsplit

import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.portfolio_comparison import (
    GetPortfolioComparisonQuery,
    PortfolioComparisonRequest,
)
from ditto_apps.registry.container import make_app_container
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_portfolio.account_ledger import (
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    create_account_event,
)


@pytest.mark.parametrize("late_field", ["created_at", "event_time"])
def test_portfolio_comparison_live_fixture_uses_production_read_paths(
    monkeypatch: pytest.MonkeyPatch,
    late_field: str,
) -> None:
    repository_root = Path(__file__).parents[4]
    namespace = runpy.run_path(
        str(repository_root / "scripts/evidence/portfolio_comparison_live_fixture.py"),
        run_name="portfolio_comparison_live_fixture_evidence",
    )
    seed = cast("Callable[[Path], dict[str, object]]", namespace["seed"])

    with tempfile.TemporaryDirectory(prefix="ditto-cmp-live-") as temporary_directory:
        root = Path(temporary_directory)
        evidence = seed(root)
        for name, path in {
            "DITTO_STATE_ROOT": root,
            "DITTO_CONFIG_ROOT": root / "config",
            "DITTO_CACHE_ROOT": root / "cache",
            "DITTO_LOG_DIR": root / "logs",
            "SQLITE_PATH": root / "metadata/metadata.sqlite",
            "DITTO_TRADING_SQLITE_PATH": root / "trading/trading.sqlite",
        }.items():
            monkeypatch.setenv(name, str(path))
        monkeypatch.setenv("ENVIRONMENT", "testing")
        params = parse_qs(urlsplit(str(evidence["frontend_path"])).query)
        container = make_app_container()
        try:
            request = PortfolioComparisonRequest(
                strategy_id=params["strategy_id"][0],
                model_portfolio_id=params["model_portfolio_id"][0],
                paper_account_id=params["paper_account_id"][0],
                manual_account_id=params["manual_account_id"][0],
                paper_session_id=params["paper_session_id"][0],
                as_of=params["as_of"][0],
                knowledge_cutoff=datetime.fromisoformat(params["knowledge_cutoff"][0]),
                publication_cutoff=datetime.fromisoformat(
                    params["publication_cutoff"][0]
                ),
                data_version_ids=tuple(params["data_version_ids"]),
            )
            comparison = container.get(GetPortfolioComparisonQuery).get(request)
            assert comparison.valuation_snapshot_id == evidence["valuation_snapshot_id"]
            assert comparison.model_vs_paper.attribution.fee_amount == Decimal("15.51")
            journal = container.get(AccountEventJournalPort)
            store = container.get(PaperSessionStorePort)
            filled = next(
                record
                for record in store.list_executions(request.paper_session_id)
                if record.result.fill is not None
            )
            assert filled.result.fill is not None
            late = request.knowledge_cutoff + timedelta(hours=1)
            # Receipt persistence precedes ledger repair: a supported crash boundary.
            store.append_execution(
                replace(
                    filled,
                    execution_id="later-receipt",
                    idempotency_key="later-receipt",
                    created_at=late
                    if late_field == "created_at"
                    else filled.created_at,
                    result=replace(
                        filled.result,
                        fill=replace(
                            filled.result.fill,
                            event_time=late
                            if late_field == "event_time"
                            else filled.result.fill.event_time,
                        ),
                    ),
                )
            )
            replay = container.get(GetPortfolioComparisonQuery).get(request)
            assert (
                replay.model_vs_paper.attribution
                == comparison.model_vs_paper.attribution
            )
            visible = container.get(GetPortfolioComparisonQuery).get(
                replace(request, knowledge_cutoff=late, publication_cutoff=late)
            )
            assert visible.model_vs_paper.attribution.fee_amount == Decimal("31.02")
            account = journal.get_account(request.manual_account_id)
            assert account is not None
            journal.append(
                create_account_event(
                    account=account,
                    draft=AccountEventDraft(
                        event_id="future-backfill",
                        event_type=AccountEventType.DEPOSIT,
                        trade_date=request.as_of,
                        settlement_date=request.as_of,
                        recorded_at=request.knowledge_cutoff + timedelta(days=1),
                        idempotency_key="future-backfill",
                        actor="user:fixture",
                        source=AccountEventSource.MANUAL_ENTRY,
                        gross_amount=Decimal("1000"),
                    ),
                )
            )
            with pytest.raises(AppQueryError, match="recorded after"):
                container.get(GetPortfolioComparisonQuery).get(request)
        finally:
            container.close()

    assert evidence["artifact_checksum"] == (
        "sha256:0b18cd5ea83a41615783ef3cd5ce2c332004b5c33db5056f3a8507af5cec24e5"
    )
    assert Decimal(cast("str", evidence["paper_unfilled_bps"])) == Decimal("3000")
    assert Decimal(cast("str", evidence["paper_fee_amount"])) == Decimal("15.51")
    assert Decimal(cast("str", evidence["manual_user_choice_bps"])) == Decimal(
        "2277.48"
    )
    assert evidence["scenario_turnover"] == 0.23328831
    assert "mode=comparison" in cast("str", evidence["frontend_path"])
    assert "valuation_snapshot_id=" in cast("str", evidence["frontend_path"])
