"""Cross-read an exact local Ditto publication with the standalone DuckDB CLI."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import polars as pl
from ditto_data.catalog.provider_payload import schema_fingerprint
from ditto_data.services.canonical_data import CanonicalDataService
from polars.testing import assert_frame_equal


def _quote(value: str, delimiter: str) -> str:
    return delimiter + value.replace(delimiter, delimiter * 2) + delimiter


def _verify_object(path: Path, checksum: str) -> None:
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError(f"object checksum mismatch: {checksum}")


def check(
    root: Path, version: str, *, historical_valuation: bool = False
) -> dict[str, object]:
    """Compare full counts and actual boundary-date rows across independent readers."""
    service = CanonicalDataService(root)
    bound = service.bind(version, historical_valuation=historical_valuation)
    cli = [
        "duckdb",
        "-batch",
        "-cmd",
        "SET threads=2",
        "-cmd",
        "SET memory_limit='256MB'",
    ]
    results = {}
    objects: dict[Path, str] = {}
    with TemporaryDirectory() as tmp:
        sample_path = Path(tmp) / "sample.parquet"
        for name, dataset in bound.manifest.datasets.items():
            paths = []
            for part in dataset.files:
                source = service.root / "objects" / f"{part.sha256}.parquet"
                path = Path(tmp) / source.name
                shutil.copyfile(source, path)
                _verify_object(path, part.sha256)
                objects[source] = part.sha256
                schema = pl.read_parquet_schema(path)
                if (
                    schema_fingerprint(pl.DataFrame(schema=schema))
                    != dataset.schema_fingerprint
                ):
                    raise ValueError(f"physical schema mismatch: {name}")
                paths.append(path)
            scan = pl.scan_parquet(paths)
            schema = scan.collect_schema()
            files = ", ".join(_quote(str(path), "'") for path in paths)
            table = f"read_parquet([{files}], hive_partitioning=false)"
            row_count = sum(part.rows for part in dataset.files)
            expected = scan.select(pl.len().alias("_rows"), pl.all().count()).collect(
                engine="streaming"
            )
            actual = json.loads(
                subprocess.check_output(
                    [
                        *cli,
                        "-json",
                        ":memory:",
                        "-c",
                        f"FROM {table} "
                        r'SELECT count(*) AS _rows, count(COLUMNS(*)) AS "\0"',
                    ],
                    text=True,
                )
            )
            if actual != expected.to_dicts() or actual[0]["_rows"] != row_count:
                raise ValueError(f"{name}: row or column non-null counts differ")
            days = sorted(
                {day for part in dataset.files for day in (part.start, part.end)}
            )
            literals = ", ".join(f"DATE '{day.isoformat()}'" for day in days)
            axis = _quote(dataset.date_column, '"')
            query = f"FROM {table} WHERE {axis} IN ({literals})"
            output = _quote(str(sample_path), "'")
            subprocess.run(
                [
                    *cli,
                    ":memory:",
                    "-c",
                    f"COPY ({query}) TO {output} (FORMAT parquet)",
                ],
                check=True,
            )
            expected_rows = scan.filter(
                pl.col(dataset.date_column).is_in(days)
            ).collect(engine="streaming")
            actual_rows = pl.read_parquet(sample_path)
            assert_frame_equal(
                actual_rows.sort(dataset.key_columns),
                expected_rows.sort(dataset.key_columns),
                check_exact=True,
            )
            results[name] = {
                "files": len(paths),
                "rows": row_count,
                "compared_rows": len(actual_rows),
                "types": sorted({str(dtype) for dtype in schema.values()}),
            }
    for source, checksum in objects.items():
        _verify_object(source, checksum)
    service.assert_usable(version)
    return {
        "version": version,
        "duckdb": subprocess.check_output(["duckdb", "--version"], text=True).strip(),
        "polars": pl.__version__,
        "datasets": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("canonical_root", type=Path)
    parser.add_argument("version")
    parser.add_argument(
        "--historical-valuation",
        action="store_true",
        help="inspect an explicitly selected restricted historical replay publication",
    )
    args = parser.parse_args()
    result = check(
        args.canonical_root,
        args.version,
        historical_valuation=args.historical_valuation,
    )
    print(json.dumps(result, indent=2))
