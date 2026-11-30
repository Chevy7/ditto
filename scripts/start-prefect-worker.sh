#!/bin/sh
# The existing terminal/nohup launcher delegates here after checkout deployment.
set -eu
repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
set -a
[ "${DITTO_SKIP_WORKER_DOTENV:-0}" = 1 ] || [ ! -f "$repo/.env" ] || . "$repo/.env"
set +a
export PREFECT_API_URL="${PREFECT_API_URL:-http://127.0.0.1:4200/api}"
export PREFECT_LOGGING_LEVEL="${PREFECT_LOGGING_LEVEL:-INFO}"
export LOGURU_LEVEL="${LOGURU_LEVEL:-INFO}"
# 收盘会话开关（票 local-096）：只管两处——02:00 修补流程末尾的收盘会话恢复，以及夜间链按日历证据判断交易日的严格口径。
# 21:55 夜间链自己的收盘发布不受它控制。未设置时默认开启；显式给出的值（包括空白）原样传出。
# 运行时只把 1 和 true 读作开启，空白或别的写法等于关闭，这里在 stderr 点名。
publish="${DITTO_PUBLISH_A_SHARE_HISTORY-true}"
case "$publish" in
  1|[Tt][Rr][Uu][Ee]|0|[Ff][Aa][Ll][Ss][Ee]) ;;
  *) echo "start-prefect-worker: DITTO_PUBLISH_A_SHARE_HISTORY is '$publish'; only 1 and true switch close sessions on" >&2 ;;
esac
export DITTO_PUBLISH_A_SHARE_HISTORY="$publish"
export DITTO_CONFIG_ROOT="${DITTO_CONFIG_ROOT:-$repo}"
export DITTO_STATE_ROOT="${DITTO_STATE_ROOT:-$repo/data}"
export DITTO_CACHE_ROOT="${DITTO_CACHE_ROOT:-$repo/.cache}"

# 代码身份（票 local-096）：规范发布要求固定的代码/环境身份，否则 worker 拉起的收盘发布恒被拒。
# 要么三个变量都由调用方给出，要么都从本检出推导（HEAD 与本机平台的环境身份），不混用。
# 只给了一部分或推导不完整时一个都不设并告警：发布被拒，而不是带着半个身份放行。
given="${DITTO_GIT_SHA:+x}${DITTO_RESEARCH_CODE_VERSION:+x}${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH:+x}"
names="${DITTO_GIT_SHA:+DITTO_GIT_SHA }${DITTO_RESEARCH_CODE_VERSION:+DITTO_RESEARCH_CODE_VERSION }${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH:+DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH}"
code_sha=""
lock_hash=""
if [ "$given" != "xxx" ]; then
  code_sha=$(git -C "$repo" rev-parse HEAD 2>/dev/null || true)
  # 只要 40 位小写十六进制：尚未有提交的检出上 rev-parse 会原样打印 HEAD。
  case "$code_sha" in *[!0-9a-f]*) code_sha="" ;; esac
  [ "${#code_sha}" = 40 ] || code_sha=""
  lock_hash=$(cd "$repo" && "$repo/.venv/bin/python" -m tooling.release.environment_identity --host 2>/dev/null || true)
fi
if [ -n "${DITTO_EXPECTED_WORKER_SHA:-}" ] && { [ "$code_sha" != "$DITTO_EXPECTED_WORKER_SHA" ] || [ -z "$lock_hash" ]; }; then
  echo "start-prefect-worker: checkout or environment does not match the watched deployment" >&2
  exit 1
fi
if [ -z "$given" ] && [ -n "$code_sha" ] && [ -n "$lock_hash" ]; then
  export DITTO_GIT_SHA="$code_sha"
  export DITTO_RESEARCH_CODE_VERSION="$code_sha"
  export DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH="$lock_hash"
elif [ "$given" != "xxx" ] && [ -n "$given$code_sha$lock_hash" ]; then
  echo "start-prefect-worker: code identity is incomplete (caller gave ${names:-none}; HEAD '$code_sha', lock hash '$lock_hash'); none exported, canonical publication stays blocked" >&2
  unset DITTO_GIT_SHA DITTO_RESEARCH_CODE_VERSION DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH
fi
exec "$repo/.venv/bin/python" -m ditto_apps.scripts.bounded_output \
  --single-instance --log "$DITTO_CACHE_ROOT/prefect-worker/worker.log" \
  -- "$repo/.venv/bin/prefect" worker start \
  --pool ditto-data-pool --name ditto-data-1 --type process "$@"
