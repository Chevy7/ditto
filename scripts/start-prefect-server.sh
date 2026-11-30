#!/bin/sh
# Keep the Prefect database and listener within the selected Ditto runtime.
set -eu
repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
export PREFECT_HOME="${PREFECT_HOME:-${DITTO_CACHE_ROOT:-$repo/.cache}/prefect-server}"
exec "$repo/.venv/bin/prefect" server start --host 127.0.0.1 --port "${DITTO_PREFECT_PORT:-4200}"
