"""The formal configuration carries the same adjudicated rulings as development.

Rulings are audited decisions, not environment knobs. A production process that
lacks them rejects the same canonical release a development process accepts.
"""

from pathlib import Path

from ditto_apps.config.loader import load_env_file
from ditto_data.config import DataSourceSettings
from ditto_platform.foundation import ConfigLoader, Environment

RULINGS = (
    "dividend_distribution_rulings",
    "dividend_amount_rulings",
    "stock_status_coverage_rulings",
)


def _settings(environment: Environment) -> DataSourceSettings:
    # The registry's file-and-validation path, minus the secrets, which come
    # from the environment or the keyring.
    values = load_env_file(
        ConfigLoader(environment, config_root=Path(__file__).resolve().parents[6]),
        "data_source",
    )
    for secret in ("tushare_token", "fred_api_key", "fuyao_api_key"):
        if values.get(secret) is None:
            values.pop(secret, None)
    return DataSourceSettings.model_validate(values)


def test_production_declares_the_same_rulings_as_development() -> None:
    production = _settings(Environment.PRODUCTION)
    development = _settings(Environment.DEVELOPMENT)

    for name in RULINGS:
        assert getattr(production, name) == getattr(development, name)
        assert getattr(production, name)
