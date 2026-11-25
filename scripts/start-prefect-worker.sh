#!/bin/sh
# The existing terminal/nohup launcher delegates here after checkout deployment.
set -eu
repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
set -a
[ ! -f "$repo/.env" ] || . "$repo/.env"
set +a
export PREFECT_API_URL="${PREFECT_API_URL:-http://127.0.0.1:4200/api}"
export PREFECT_LOGGING_LEVEL="${PREFECT_LOGGING_LEVEL:-INFO}"
export LOGURU_LEVEL="${LOGURU_LEVEL:-INFO}"
export DITTO_CONFIG_ROOT="${DITTO_CONFIG_ROOT:-$repo}"
export DITTO_STATE_ROOT="${DITTO_STATE_ROOT:-$repo/data}"
export DITTO_CACHE_ROOT="${DITTO_CACHE_ROOT:-$repo/.cache}"

# 代码身份（票 local-096）：规范发布要求固定的代码/环境身份，否则 worker 拉起的收盘发布恒被拒。
# 三个变量要么全部由调用方给出，要么全部从本检出推导（HEAD 与本机平台的环境身份），不混用。
# 推导不完整时一个都不设并告警，保持原行为：发布被拒，而不是带着半个身份放行。
if [ -z "${DITTO_GIT_SHA:-}${DITTO_RESEARCH_CODE_VERSION:-}${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH:-}" ]; then
  code_sha=$(git -C "$repo" rev-parse HEAD 2>/dev/null || true)
  lock_hash=$(cd "$repo" && "$repo/.venv/bin/python" -m tooling.release.environment_identity --host 2>/dev/null || true)
  if [ -n "$code_sha" ] && [ -n "$lock_hash" ]; then
    export DITTO_GIT_SHA="$code_sha"
    export DITTO_RESEARCH_CODE_VERSION="$code_sha"
    export DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH="$lock_hash"
  elif [ -n "$code_sha" ] || [ -n "$lock_hash" ]; then
    echo "start-prefect-worker: code identity is incomplete (HEAD '$code_sha', lock hash '$lock_hash'); none exported, canonical publication stays blocked" >&2
  fi
fi
exec "$repo/.venv/bin/python" -m ditto_apps.scripts.bounded_output \
  --log "$DITTO_CACHE_ROOT/prefect-worker/worker.log" \
  -- "$repo/.venv/bin/prefect" worker start \
  --pool ditto-data-pool --name ditto-data-1 --type process "$@"
