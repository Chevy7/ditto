"""Fail closed on invalid shipped or local DQ configuration."""

from pathlib import Path

import pytest
from ditto_data.di.quality import QualityProvider
from ditto_data.quality.config import DQSettings


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        ("dataset: stock_daily\ntechnical: [", "parse"),
        ("dataset: stock_daily\n", "description"),
        ("dataset: stock_daliy\ndescription: typo", "Unknown DQ dataset 'stock_daliy'"),
        (
            "dataset: stock_daily\ndescription: bad\ntechnical: []\ntechnical: []",
            "duplicate key",
        ),
        ("[]\n", "dictionary"),
        ("!!python/name:builtins.str ''\n", "could not determine a constructor"),
        (
            "dataset: stock_daily\ndescription: bad\ntechnical: [{rule: not_nul}]",
            "not_nul",
        ),
        (
            "dataset: stock_daily\ndescription: bad\nbusiness: [{rule: unique}]",
            "unique",
        ),
        (
            "dataset: stock_daily\ndescription: bad\ntechnical: [{rule: unique}]",
            "columns",
        ),
        (
            "dataset: stock_daily\ndescription: bad\nstatistical:\n"
            "  - rule: cross_source_compare\n    fields: [close]\n"
            "    key_columns: [trade_date]\n"
            "    tolerance_rules: {close: {method: unknown}}\n",
            "method",
        ),
    ],
)
def test_invalid_override_fails_with_path_and_reason(
    tmp_path: Path, content: str, detail: str
) -> None:
    data_root = tmp_path / "state"
    override = data_root / "config/dq/stock_daily.yml"
    override.parent.mkdir(parents=True)
    override.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError) as exc:
        QualityProvider().dq_spec(
            DQSettings(config_root=Path(__file__).resolve().parents[5]), data_root
        )

    assert str(override) in str(exc.value)
    assert detail in str(exc.value)


def test_valid_yaml_override_replaces_default_but_duplicate_files_fail(
    tmp_path: Path,
) -> None:
    quality = QualityProvider()
    settings = DQSettings(config_root=Path(__file__).resolve().parents[5])
    override = tmp_path / "config/dq/stock_daily.yaml"
    override.parent.mkdir(parents=True)
    content = (
        "dataset: stock_daily\ndescription: override\n"
        "technical: [{rule: not_null, columns: [source_ticker]}]"
    )
    override.write_text(content, encoding="utf-8")
    spec = quality.dq_spec(settings, tmp_path)
    assert spec.datasets["stock_daily"].description == "override"
    assert "calendar" in spec.datasets

    second = override.with_name("stock_rules.yml")
    second.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate DQ dataset") as error:
        quality.dq_spec(settings, tmp_path)
    assert str(second) in str(error.value)
