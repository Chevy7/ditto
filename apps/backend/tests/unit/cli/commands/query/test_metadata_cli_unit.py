"""CLI metadata query command unit tests."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

import pytest
from ditto_apps.cli.commands.query import metadata as metadata_cli
from typer.testing import CliRunner


class _FakeMetadataFacade:
    def __init__(self, row: dict[str, object] | None) -> None:
        self._row = row

    def get_instrument(self, instrument_id: int) -> dict[str, object] | None:
        if self._row and self._row["instrument_id"] == instrument_id:
            return self._row
        return None


@pytest.mark.unit
def test_cli_query_metadata_instrument_json_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI ``query metadata instrument`` renders instrument JSON cleanly."""
    facade = _FakeMetadataFacade(
        {
            "instrument_id": 1001,
            "ticker": "600519",
            "name": "贵州茅台",
            "asset_class": "stock",
            "exchange": "SSE",
            "list_date": "2001-08-27",
            "is_active": 1,
        }
    )

    @contextmanager
    def _fake_ctx() -> Generator[_FakeMetadataFacade]:
        yield facade

    monkeypatch.setattr(metadata_cli, "_get_metadata_facade", _fake_ctx)
    runner = CliRunner()
    result = runner.invoke(metadata_cli.app, ["instrument", "1001", "--json"])
    assert result.exit_code == 0
    assert '"ticker": "600519"' in result.stdout
    assert '"price_increment": "0.01"' in result.stdout


@pytest.mark.unit
def test_output_json_serializes_decimal_price_increment(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``output_json`` serializes ``Decimal`` fields cleanly via ``mode='json'``."""
    from decimal import Decimal

    from ditto_apps.cli.output import output_json
    from ditto_apps.models.metadata import to_instrument

    etf = to_instrument(
        {
            "instrument_id": 510300,
            "ticker": "510300",
            "name": "沪深300ETF",
            "asset_class": "etf",
            "exchange": "SSE",
            "is_active": 1,
        }
    )
    assert etf.price_increment == Decimal("0.001")
    output_json([etf])
    out = capsys.readouterr().out
    assert '"price_increment": "0.001"' in out
