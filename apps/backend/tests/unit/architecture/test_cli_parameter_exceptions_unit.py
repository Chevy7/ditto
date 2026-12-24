from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[5]
_TYPER_INJECTION_REASON = "CLI 命令回调\uff0c参数由 Typer 注入"
_APPROVED_PLR0913_NOQA_LINES: tuple[tuple[str, str], ...] = (
    (
        "apps/backend/src/ditto_apps/cli/commands/data.py",
        f"def heal_holes_cmd(  # noqa: PLR0913 — {_TYPER_INJECTION_REASON}",
    ),
    (
        "packages/application/src/ditto_application/commands/quality_reconciliation.py",
        "def __init__(  # noqa: PLR0913 — 协作端口按数据集一次注入，收拢对账编排",  # noqa: RUF001 — 与被核对源码行逐字一致
    ),
)


def _production_plr0913_noqa_lines() -> tuple[tuple[str, str], ...]:
    lines: list[tuple[str, str]] = []
    production_sources = (
        *(_REPO_ROOT / "packages").glob("*/src/**/*.py"),
        *(_REPO_ROOT / "apps" / "backend" / "src").glob("**/*.py"),
    )
    for path in sorted(production_sources):
        rel_path = str(path.relative_to(_REPO_ROOT))
        for line in path.read_text(encoding="utf-8").splitlines():
            if "# noqa: PLR0913" in line:
                lines.append((rel_path, line.strip()))
    return tuple(lines)


def test_production_plr0913_suppressions_are_bounded_typer_callbacks() -> None:
    assert _production_plr0913_noqa_lines() == _APPROVED_PLR0913_NOQA_LINES
