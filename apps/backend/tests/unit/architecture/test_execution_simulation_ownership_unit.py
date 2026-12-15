from scripts.architecture import check_architecture_smells as _module

_MODULE = _module


def test_execution_simulation_terms_are_guarded() -> None:
    terms: tuple[str, ...] = _MODULE.EXECUTION_SIMULATION_OWNERSHIP_TERMS

    assert "BacktestBrokerage" in terms
    assert "BrokerageModel" in terms
    assert "AShareFillModel" in terms
    assert "FixedBpsSlippage" in terms


def test_execution_simulation_guard_reports_backtest_owned_terms() -> None:
    check = _MODULE.check_execution_no_simulation_ownership

    errors = check(
        "class BacktestBrokerage: ...",
        "packages/execution/src/ditto_execution/brokerage.py",
    )

    assert errors == [
        "packages/execution/src/ditto_execution/brokerage.py: "
        "execution owns backtest simulation term 'BacktestBrokerage'",
    ]


def test_execution_legacy_sqlite_storage_guard_reports_modules() -> None:
    check = _MODULE.check_execution_sqlite_legacy_not_extension_point
    rel_path = (
        "packages/execution/src/ditto_execution/storage/sqlite/legacy/signal_writer.py"
    )

    errors = check(rel_path)

    assert errors == [
        f"{rel_path}: "
        "execution sqlite legacy storage is not a permanent extension point; "
        "use ditto_execution.storage.sqlite.account_journal",
    ]
