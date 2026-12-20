"""Qualify active strategies against the same exact input as backtest submission."""

from collections.abc import Mapping, Sequence
from datetime import date

from ditto_application.contracts.published_history import BacktestPublicationRequest
from ditto_application.exceptions import AppError
from ditto_application.queries.backtest import BacktestHistoricalCoverageQuery
from ditto_application.queries.strategy import StrategyQueryFacade


def verify_publications(
    catalog: StrategyQueryFacade,
    query: BacktestHistoricalCoverageQuery,
    day: date,
    *,
    strategy_ids: Sequence[str] = (),
    versions: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    """Return a fail-closed report for the requested strategies or prepared scopes."""
    checks: list[dict[str, object]] = []
    checked_scopes: set[str] = set()
    for strategy_id in dict.fromkeys(
        strategy_ids or [spec.strategy_id for spec in catalog.list_specs()]
    ):
        active = catalog.get_active_published(strategy_id)
        if active is None:
            if strategy_ids:
                checks.append(
                    {
                        "strategy_id": strategy_id,
                        "eligible": False,
                        "reason": "NO_ACTIVE_STRATEGY",
                    }
                )
            continue
        requested_version = None
        if versions is not None:
            scope = active.spec_json.get("universe")
            if not isinstance(scope, str):
                checks.append(
                    {
                        "strategy_id": strategy_id,
                        "eligible": False,
                        "reason": "STRATEGY_SCOPE_MISSING",
                    }
                )
                continue
            if scope not in versions:
                continue
            checked_scopes.add(scope)
            requested_version = versions[scope]
        row: dict[str, object] = {
            "strategy_id": strategy_id,
            "strategy_version": active.version,
        }
        try:
            coverage = query.read(
                BacktestPublicationRequest(
                    strategy_id,
                    active.version,
                    data_version_id=requested_version,
                    start_date=day,
                    end_date=day,
                )
            )
        except (AppError, ValueError, OSError) as exc:
            row.update(eligible=False, reason=str(exc))
        else:
            mismatch = (
                requested_version is not None
                and coverage.data_version_id != requested_version
            )
            row.update(
                eligible=coverage.eligible and not mismatch,
                reason="PUBLICATION_IDENTITY_MISMATCH" if mismatch else coverage.reason,
                scope_key=coverage.scope_key,
                data_version_id=coverage.data_version_id,
                missing_datasets=coverage.missing_datasets,
            )
        checks.append(row)
    for scope in sorted(set(versions or ()) - checked_scopes):
        checks.append(
            {"scope_key": scope, "eligible": False, "reason": "NO_ACTIVE_STRATEGY"}
        )
    return checks


def publications_ready(checks: Sequence[Mapping[str, object]]) -> bool:
    """An empty or incomplete strategy report cannot release any scope."""
    return bool(checks) and all(row["eligible"] is True for row in checks)
