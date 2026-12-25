"""Apps non-registry layer must never import ``ditto_data`` directly."""

from pathlib import Path

FORBIDDEN_NON_REGISTRY_IMPORTS = (
    "from ditto_data",
    "import ditto_data",
)


def test_apps_non_registry_code_does_not_import_forbidden_data_barrels() -> None:
    """Non-registry ``ditto_apps`` modules route data via ``ditto_application``."""
    offenders: list[str] = []
    for path in Path("apps/backend/src/ditto_apps").rglob("*.py"):
        rel = path.as_posix()
        if "/registry/" in rel:
            continue
        source = path.read_text(encoding="utf-8")
        if any(pattern in source for pattern in FORBIDDEN_NON_REGISTRY_IMPORTS):
            offenders.append(rel)
    assert offenders == [], "\n".join(offenders)
