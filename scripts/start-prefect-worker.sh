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

# 代码身份（票 local-096）：规范发布要求固定的代码/环境身份，否则 worker 拉起的收盘发布
# 恒被拒。flow 按本检出的 HEAD 导入代码，所以默认取 HEAD 与本机平台的环境身份；调用方
# 显式给出的值优先。取不到 HEAD（不是 git 检出）时三项都不设，保持原行为。
code_sha="${DITTO_GIT_SHA:-$(git -C "$repo" rev-parse HEAD 2>/dev/null || true)}"
if [ -n "$code_sha" ]; then
  export DITTO_GIT_SHA="$code_sha"
  export DITTO_RESEARCH_CODE_VERSION="${DITTO_RESEARCH_CODE_VERSION:-$code_sha}"
  lock_hash="${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH:-$(cd "$repo" && "$repo/.venv/bin/python" -c 'import platform, sys; from pathlib import Path; from tooling.release.environment_identity import environment_identity; print(environment_identity(Path.cwd(), platform=f"{sys.platform}/{platform.machine()}"))' 2>/dev/null || true)}"
  if [ -n "$lock_hash" ]; then
    export DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH="$lock_hash"
  fi
fi
exec "$repo/.venv/bin/python" -m ditto_apps.scripts.bounded_output \
  --log "$DITTO_CACHE_ROOT/prefect-worker/worker.log" \
  -- "$repo/.venv/bin/prefect" worker start \
  --pool ditto-data-pool --name ditto-data-1 --type process "$@"
