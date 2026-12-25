"""
Unit tests for backtest trigger endpoint logic.

Tests request → command → response mapping and error handling.
Route handler is wrapped by Dishka @inject, so we test mapping
logic directly without the DI container.
"""

from __future__ import annotations

import pytest
from ditto_application.commands.backtest import BacktestRunCommand, BacktestRunResult
from ditto_application.exceptions import AppCommandError, AppProcessError
from ditto_apps.api.errors import BadRequestError
from ditto_apps.models.backtest import (
    BacktestRunTriggerResponse,
    CreateBacktestRunRequest,
)
from pydantic import ValidationError


class TestCreateBacktestRunRequest:
    """Tests for request model validation."""

    def test_explicit_version_is_preserved_and_validated(self) -> None:
        body = CreateBacktestRunRequest.model_validate(
            {
                "strategy_id": "test",
                "strategy_version": 3,
                "start_date": "2025-01-01",
                "end_date": "2025-01-31",
            }
        )
        assert body.strategy_version == 3
        for invalid in (0, -1, True, "3"):
            with pytest.raises(ValidationError):
                CreateBacktestRunRequest.model_validate(
                    {**body.model_dump(), "strategy_version": invalid}
                )

    def test_default_values(self) -> None:
        """默认 initial_cash=1M, phase=POST_CLOSE, as_of_date=None."""
        body = CreateBacktestRunRequest(
            strategy_id="test",
            start_date="2025-01-01",
            end_date="2025-01-31",
        )
        assert body.initial_cash == 1_000_000.0
        assert body.phase == "POST_CLOSE"
        assert body.as_of_date is None

    def test_custom_values(self) -> None:
        """自定义 initial_cash, as_of_date 与 phase."""
        body = CreateBacktestRunRequest(
            strategy_id="my-strategy",
            start_date="2025-01-01",
            end_date="2025-06-30",
            as_of_date="2025-06-29",
            phase="PRE_OPEN",
            initial_cash=500_000.0,
        )
        assert body.initial_cash == 500_000.0
        assert body.as_of_date is not None
        assert body.as_of_date.isoformat() == "2025-06-29"
        assert body.phase == "PRE_OPEN"

    def test_empty_strategy_id_rejected(self) -> None:
        """空 strategy_id 被拒绝."""
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest(
                strategy_id="",
                start_date="2025-01-01",
                end_date="2025-01-31",
            )

    def test_zero_initial_cash_rejected(self) -> None:
        """initial_cash=0 被拒绝."""
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest(
                strategy_id="test",
                start_date="2025-01-01",
                end_date="2025-01-31",
                initial_cash=0.0,
            )


class TestBodyToCommandMapping:
    """Tests for request body → BacktestRunCommand mapping."""

    def test_basic_mapping(self) -> None:
        """基本字段映射."""
        body = CreateBacktestRunRequest(
            strategy_id="momentum-etf",
            start_date="2025-01-01",
            end_date="2025-03-31",
        )
        command = BacktestRunCommand(
            strategy_id=body.strategy_id,
            start_date=body.start_date,
            end_date=body.end_date,
            initial_cash=body.initial_cash,
            phase=body.phase,
        )
        assert command.strategy_id == "momentum-etf"
        assert command.start_date == "2025-01-01"
        assert command.end_date == "2025-03-31"
        assert command.initial_cash == 1_000_000.0
        assert command.phase == "POST_CLOSE"

    def test_strict_date_format_rejects_compact_and_numeric_dates(self) -> None:
        """非 YYYY-MM-DD 格式（如 20250101 或整数 0）在边界拒绝."""
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest.model_validate(
                {
                    "strategy_id": "test",
                    "start_date": "20250101",
                    "end_date": "2025-01-31",
                }
            )
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest.model_validate(
                {
                    "strategy_id": "test",
                    "start_date": "2025-01-01",
                    "end_date": "2025-01-31",
                    "as_of_date": 0,
                }
            )


class TestResultToResponseMapping:
    """Tests for BacktestRunResult → BacktestRunTriggerResponse mapping."""

    def test_basic_mapping(self) -> None:
        """基本字段映射."""
        result = BacktestRunResult(
            run_id="abc12345",
            strategy_id="momentum-etf",
            status="pending",
        )
        response = BacktestRunTriggerResponse(
            run_id=result.run_id,
            strategy_id=result.strategy_id,
            status=result.status,
        )
        assert response.run_id == "abc12345"
        assert response.strategy_id == "momentum-etf"
        assert response.status == "pending"


class TestErrorHandlerMapping:
    """Tests for ValueError → BadRequestError(400) mapping."""

    def test_strategy_not_found(self) -> None:
        """Strategy not found → 400."""
        exc = AppCommandError("Strategy not found: missing")
        api_exc = BadRequestError(str(exc))
        assert api_exc.status_code == 400
        assert "Strategy not found" in api_exc.message

    def test_invalid_dates(self) -> None:
        """Invalid dates → 400."""
        exc = AppCommandError(
            "日期范围无效: start_date=2025-06-30 > end_date=2025-01-01"
        )
        api_exc = BadRequestError(str(exc))
        assert api_exc.status_code == 400
        assert "日期范围无效" in api_exc.message

    def test_factor_compile_failure(self) -> None:
        """Factor compile failure → 400."""
        exc = AppProcessError("编译失败 (signal_0): bad expr")
        api_exc = BadRequestError(str(exc))
        assert api_exc.status_code == 400
        assert "编译失败" in api_exc.message


class TestRaiseBusinessErrorBacktest:
    """Tests for raise_business_error — backtest 路由使用 default_conflict=True."""

    def test_not_found_raises_404(self) -> None:
        """'not found' 错误映射为 404."""
        from ditto_apps.api.errors import NotFoundError, raise_business_error

        exc = AppCommandError("Run not found: missing")
        with pytest.raises(NotFoundError) as exc_info:
            raise_business_error(exc, default_conflict=True)
        assert exc_info.value.status_code == 404

    def test_generic_error_raises_409(self) -> None:
        """非 not found 错误默认映射为 409（backtest 特有行为）。"""
        from ditto_apps.api.errors import ConflictError, raise_business_error

        exc = AppCommandError("Some other error")
        with pytest.raises(ConflictError) as exc_info:
            raise_business_error(exc, default_conflict=True)
        assert exc_info.value.status_code == 409

    def test_case_insensitive_matching(self) -> None:
        """大小写不敏感匹配 'Not Found'."""
        from ditto_apps.api.errors import NotFoundError, raise_business_error

        exc = AppCommandError("Run Not Found: xyz")
        with pytest.raises(NotFoundError) as exc_info:
            raise_business_error(exc, default_conflict=True)
        assert exc_info.value.status_code == 404


class TestSingleTrackHandlerAndResolutionBoundaries:
    """Public-seam unit tests for Z3 5-block handlers, spec_resolution, and G2 purge."""

    def test_spec_resolution_boundaries(self, tmp_path: object) -> None:
        from datetime import date
        from pathlib import Path
        from typing import Any, cast

        from ditto_application.exceptions import (
            AppNotFoundError,
            AppValidationError,
        )
        from ditto_application.processes.strategy.spec_resolution import (
            canonical_spec_hex64,
            resolve_backtest_clock_cutoff,
            resolve_strategy_spec,
        )
        from ditto_platform.foundation import SQLitePool
        from ditto_strategy.specs.store import SQLiteStrategySpecStore

        digest = canonical_spec_hex64("custom-non-hex-fingerprint")
        assert len(digest) == 64

        with pytest.raises(AppValidationError) as bad_phase:
            resolve_backtest_clock_cutoff(
                date(2025, 1, 2),
                date(2025, 1, 10),
                phase=cast(Any, "MIDDAY"),
            )
        assert bad_phase.value.error_code == "INVALID_QUERY_PHASE"

        with pytest.raises(AppValidationError) as min_pre_open:
            resolve_backtest_clock_cutoff(
                date.min,
                date(2025, 1, 10),
                as_of_date=date.min,
                phase="PRE_OPEN",
            )
        assert min_pre_open.value.error_code == "INVALID_DATE_RANGE"

        pool = SQLitePool(db_path=str(Path(str(tmp_path)) / "spec_res.sqlite"))
        store = SQLiteStrategySpecStore(pool)
        store.init_schema()
        with pytest.raises(AppValidationError) as bad_ver:
            resolve_strategy_spec(store, strategy_id="s1", strategy_version=0)
        assert bad_ver.value.error_code == "INVALID_STRATEGY_VERSION"

        with pytest.raises(AppNotFoundError) as missing_ver:
            resolve_strategy_spec(store, strategy_id="s1", strategy_version=99)
        assert missing_ver.value.error_code == "STRATEGY_VERSION_NOT_FOUND"
        pool.close_all()

    def test_trigger_error_boundaries(self, tmp_path: object) -> None:
        from datetime import UTC, datetime
        from pathlib import Path
        from unittest.mock import MagicMock

        from ditto_application.commands.backtest import (
            BacktestRunCommand,
            BacktestRunHandler,
        )
        from ditto_application.exceptions import (
            AppConflictError,
            AppValidationError,
        )
        from ditto_application.runtime.mutation_idempotency import (
            build_mutation_idempotency,
            canonical_request_hash,
            mutation_event_id,
        )
        from ditto_kernel.strategy import RunStatus
        from ditto_platform.foundation import SQLitePool, json_dumps
        from ditto_strategy.runs.models import StrategyRunRecord
        from ditto_strategy.services.strategy_run_service import (
            StrategyRunLifecycleStore,
        )
        from ditto_strategy.specs.models import (
            AlphaRankingBlock,
            StrategySpec,
            UniverseMaskBlock,
        )
        from ditto_strategy.specs.store import SQLiteStrategySpecStore
        from ditto_strategy.storage.sqlite.schema import BACKTEST_RUNS_DDL
        from ditto_strategy.storage.sqlite.strategy_run_store import (
            SQLiteStrategyRunReader,
            SQLiteStrategyRunWriter,
        )

        db_file = Path(str(tmp_path)) / "runs_cov.sqlite"
        pool = SQLitePool(db_path=str(db_file))
        spec_store = SQLiteStrategySpecStore(pool)
        spec_store.init_schema()
        now_ts = datetime(2026, 12, 25, tzinfo=UTC)
        spec = StrategySpec(
            strategy_id="s_cov",
            name="Coverage Strategy",
            version=1,
            state="active",
            universe=UniverseMaskBlock(asset_class="etf", min_listing_days=10),
            alpha=AlphaRankingBlock(composite_expression="-ts_delta(close, 5)"),
            created_at=now_ts,
            updated_at=now_ts,
        )
        spec_store.save(spec)

        conn = pool.get_connection()
        conn.executescript(BACKTEST_RUNS_DDL)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS backtest_artifact ("
            "artifact_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, "
            "artifact_type TEXT NOT NULL, file_path TEXT, content TEXT, "
            "metadata TEXT, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS backtest_run_checkpoint ("
            "run_id TEXT PRIMARY KEY, payload TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS backtest_audit_batch ("
            "batch_id TEXT PRIMARY KEY, run_id TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS execution_audit ("
            "id INTEGER PRIMARY KEY, run_id TEXT NOT NULL)"
        )
        pool.commit()
        writer = SQLiteStrategyRunWriter(pool=pool)
        reader = SQLiteStrategyRunReader(pool=pool)
        run_svc = StrategyRunLifecycleStore(reader=reader, writer=writer)

        trigger = BacktestRunHandler(strategy_store=spec_store, run_service=run_svc)
        with pytest.raises(AppValidationError) as bad_cash:
            trigger.handle(
                BacktestRunCommand(
                    strategy_id="s_cov",
                    start_date="2025-01-02",
                    end_date="2025-01-20",
                    initial_cash=0.0,
                )
            )
        assert bad_cash.value.error_code == "INVALID_INITIAL_CASH"

        with pytest.raises(AppValidationError) as bad_cal:
            trigger.handle(
                BacktestRunCommand(
                    strategy_id="s_cov",
                    start_date="2025-02-30",
                    end_date="2025-03-10",
                )
            )
        assert bad_cal.value.error_code == "INVALID_START_DATE"

        idem_bad = build_mutation_idempotency(
            operation_id="backtest_create",
            resource_id="s_cov",
            raw_key="idem-corrupt-json",
            request_payload={"k": 1},
        )
        bad_run_id = canonical_request_hash(mutation_event_id(idem_bad))
        writer.save(
            StrategyRunRecord(
                run_id=bad_run_id,
                strategy_id="s_cov",
                strategy_version="1",
                mode="backtest",
                status=RunStatus.PENDING,
                config_json="[1, 2, 3]",
            )
        )
        with pytest.raises(AppConflictError):
            trigger.handle(
                BacktestRunCommand(
                    strategy_id="s_cov",
                    start_date="2025-01-02",
                    end_date="2025-01-20",
                    idempotency=idem_bad,
                )
            )
        corrupt_svc = MagicMock(spec=["get_run"])
        corrupt_svc.get_run.return_value = StrategyRunRecord(
            run_id=bad_run_id,
            strategy_id="s_cov",
            strategy_version="1",
            mode="backtest",
            status=RunStatus.PENDING,
            config_json="{not-json",
        )
        with pytest.raises(AppConflictError):
            BacktestRunHandler(
                strategy_store=spec_store, run_service=corrupt_svc
            ).handle(
                BacktestRunCommand(
                    strategy_id="s_cov",
                    start_date="2025-01-02",
                    end_date="2025-01-20",
                    idempotency=idem_bad,
                )
            )

        idem_ver = build_mutation_idempotency(
            operation_id="backtest_create",
            resource_id="s_cov",
            raw_key="idem-bad-ver",
            request_payload={"k": 2},
        )
        ver_run_id = canonical_request_hash(mutation_event_id(idem_ver))
        writer.save(
            StrategyRunRecord(
                run_id=ver_run_id,
                strategy_id="s_cov",
                strategy_version="2",
                mode="backtest",
                status=RunStatus.PENDING,
                config_json=json_dumps({"strategy_version": 1}),
            )
        )
        with pytest.raises(AppConflictError):
            trigger.handle(
                BacktestRunCommand(
                    strategy_id="s_cov",
                    start_date="2025-01-02",
                    end_date="2025-01-20",
                    idempotency=idem_ver,
                )
            )
        pool.close_all()

    def test_cancel_retry_and_purge_error_boundaries(self, tmp_path: object) -> None:
        from datetime import UTC, datetime
        from pathlib import Path
        from unittest.mock import MagicMock

        from ditto_application.commands.backtest import (
            CancelRunHandler,
            RetryRunCommand,
            RetryRunHandler,
        )
        from ditto_application.exceptions import AppConflictError
        from ditto_application.runtime.mutation_idempotency import (
            build_mutation_idempotency,
        )
        from ditto_apps.cli.main import app as cli_app
        from ditto_kernel.strategy import RunStatus
        from ditto_platform.foundation import SQLitePool, json_dumps
        from ditto_strategy.errors import StrategyError
        from ditto_strategy.runs.models import StrategyRunRecord
        from ditto_strategy.services.strategy_run_service import (
            StrategyRunLifecycleStore,
        )
        from ditto_strategy.specs.models import (
            AlphaRankingBlock,
            StrategySpec,
            UniverseMaskBlock,
        )
        from ditto_strategy.specs.store import serialize_strategy_spec
        from ditto_strategy.storage.sqlite.schema import BACKTEST_RUNS_DDL
        from ditto_strategy.storage.sqlite.strategy_run_store import (
            SQLiteStrategyRunReader,
            SQLiteStrategyRunWriter,
        )
        from typer.testing import CliRunner

        now_ts = datetime(2026, 12, 25, tzinfo=UTC)
        spec = StrategySpec(
            strategy_id="s_cov",
            name="Coverage Strategy",
            version=1,
            state="active",
            universe=UniverseMaskBlock(asset_class="etf", min_listing_days=10),
            alpha=AlphaRankingBlock(composite_expression="-ts_delta(close, 5)"),
            created_at=now_ts,
            updated_at=now_ts,
        )
        pool = SQLitePool(db_path=str(Path(str(tmp_path)) / "retry_cov.sqlite"))
        conn = pool.get_connection()
        conn.executescript(BACKTEST_RUNS_DDL)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS backtest_artifact ("
            "artifact_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, "
            "artifact_type TEXT NOT NULL, file_path TEXT, content TEXT, "
            "metadata TEXT, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS backtest_run_checkpoint ("
            "run_id TEXT PRIMARY KEY, payload TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS backtest_audit_batch ("
            "batch_id TEXT PRIMARY KEY, run_id TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS execution_audit ("
            "id INTEGER PRIMARY KEY, run_id TEXT NOT NULL)"
        )
        pool.commit()
        writer = SQLiteStrategyRunWriter(pool=pool)
        reader = SQLiteStrategyRunReader(pool=pool)
        run_svc = StrategyRunLifecycleStore(reader=reader, writer=writer)

        # CancelRunHandler fallback guards on minimal run service mock
        bare_svc = MagicMock(spec=["get_run", "mark_cancelled"])
        bare_svc.get_run.return_value = StrategyRunRecord(
            run_id="r1",
            strategy_id="s_cov",
            strategy_version="1",
            mode="backtest",
            status=RunStatus.FAILED,
        )
        cancel_bare = CancelRunHandler(run_service=bare_svc)
        with pytest.raises(AppCommandError, match="does not support deletion"):
            cancel_bare.delete_terminal("r1")
        with pytest.raises(AppCommandError, match="does not support legacy purge"):
            cancel_bare.purge_legacy_runs(
                archive_path=Path(str(tmp_path)) / "x.json",
                reason="test",
                purged_at="2026-12-25T00:00:00Z",
            )

        # RetryRunHandler: unpinned error, non-dict config, code-version mismatch,
        # and idempotent retry recovery after worker submission rollback
        retry = RetryRunHandler(run_service=run_svc)
        writer.save(
            StrategyRunRecord(
                run_id="unpinned-completed",
                strategy_id="s_cov",
                strategy_version="1",
                mode="backtest",
                status=RunStatus.COMPLETED,
                config_json=json_dumps({"start_date": "2025-01-02"}),
            )
        )
        with pytest.raises(AppConflictError) as unpinned_exc:
            retry.handle(RetryRunCommand(run_id="unpinned-completed"))
        assert unpinned_exc.value.error_code == "BACKTEST_RERUN_UNSUPPORTED"

        writer.save(
            StrategyRunRecord(
                run_id="list-cfg-failed",
                strategy_id="s_cov",
                strategy_version="1",
                mode="backtest",
                status=RunStatus.FAILED,
                config_json="[1, 2, 3]",
            )
        )
        with pytest.raises(AppCommandError, match="must be an object"):
            retry.handle(RetryRunCommand(run_id="list-cfg-failed"))

        pinned_cfg: dict[str, object] = {
            "engine_track": "track2",
            "start_date": "2025-01-02",
            "end_date": "2025-01-20",
            "verified_spec_hash": spec.spec_hash,
            "strategy_spec_json": serialize_strategy_spec(spec),
            "resume_from_run_id": "ckpt-0",
            "workbench_code_version": "sha-old",
        }
        writer.save(
            StrategyRunRecord(
                run_id="pinned-parent",
                strategy_id="s_cov",
                strategy_version="1",
                mode="backtest",
                status=RunStatus.FAILED,
                config_json=json_dumps(pinned_cfg),
            )
        )
        with pytest.raises(AppConflictError, match="Checkpoint code identity differs"):
            retry.handle(
                RetryRunCommand(
                    run_id="pinned-parent",
                    workbench_code_version="sha-new",
                )
            )

        retry_idem = build_mutation_idempotency(
            operation_id="backtest_retry",
            resource_id="pinned-parent",
            raw_key="idem-retry-1",
            request_payload={"run_id": "pinned-parent"},
        )
        child_id = retry.handle(
            RetryRunCommand(
                run_id="pinned-parent",
                idempotency=retry_idem,
                workbench_code_version="sha-old",
            )
        )
        retry.mark_submission_failed(
            child_id, "Failed to submit backtest worker: transient error"
        )
        failed_child = run_svc.get_run(child_id)
        assert failed_child is not None
        assert failed_child.status == RunStatus.FAILED
        recovered_id = retry.handle(
            RetryRunCommand(
                run_id="pinned-parent",
                idempotency=retry_idem,
                workbench_code_version="sha-old",
            )
        )
        assert recovered_id == child_id
        recovered_child = run_svc.get_run(child_id)
        assert recovered_child is not None
        assert recovered_child.status == RunStatus.PENDING

        # StrategyRunLifecycleStore writer lacking purge_legacy_runs + OSError rollback
        no_purge_store = StrategyRunLifecycleStore(
            reader=reader, writer=MagicMock(spec=[])
        )
        with pytest.raises(StrategyError, match="does not support legacy purge"):
            no_purge_store.purge_legacy_runs(
                archive_path=Path(str(tmp_path)) / "np.json",
                reason="test",
                purged_at="2026-12-25T00:00:00Z",
            )

        dir_as_file = Path(str(tmp_path)) / "occupied_dir"
        dir_as_file.mkdir()
        with pytest.raises(StrategyError, match="Failed to purge legacy backtest runs"):
            writer.purge_legacy_runs(
                archive_path=dir_as_file,
                reason="test",
                purged_at="2026-12-25T00:00:00Z",
            )
        pool.close_all()

        # CLI confirmation guard (--yes omitted -> exit code 2)
        cli_res = CliRunner().invoke(cli_app, ["ops", "purge-legacy-backtest-runs"])
        assert cli_res.exit_code == 2
        assert "confirmation_required" in cli_res.stdout
