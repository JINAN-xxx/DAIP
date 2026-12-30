#!/usr/bin/env bash
set -euo pipefail

CORE_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CORE_CONFIG="${CORE_ENV_FILE:-$CORE_ROOT/deploy/core/.env.core}"

usage() {
  cat <<'USAGE'
Usage: ./deploy.sh [--env-file NEW_CORE_FILE] [--acr] COMMAND [COMPOSE_ARGS...]

  init       Create fresh local HTTP configuration; never overwrite a file
  check-env  Report missing environment keys and optional services without printing values
  sync-env   Append missing safe defaults to the existing instance file
  init-minio Add independent business MinIO credentials to an existing env file
  init-redis Add an independent Redis password to an existing env file
  build      Build only the new platform images
  up         Start the new platform in the background and wait for health
  down       Stop the new platform; keep persistent volumes
  config     Validate/render the new Compose configuration (contains secrets)
  ps|logs|exec|run|pull|stop|start|restart
             Forward to the isolated new Compose project

The default configuration is deploy/core/.env.core. Root .env is never loaded.
Use --acr to pull Linux x86_64 dependencies from Alibaba Cloud and build with the Tsinghua PyPI mirror.
Create an administrator explicitly: ./deploy.sh exec api daip create-admin --username admin
USAGE
}

CORE_ACR=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file)
      if [[ $# -lt 3 || -z "$2" || "$2" == --* ]]; then
        usage >&2
        exit 2
      fi
      CORE_CONFIG="$2"
      shift 2
      ;;
    --acr)
      CORE_ACR=true
      shift
      ;;
    *)
      break
      ;;
  esac
done

CORE_COMMAND="${1:-help}"
if [[ $# -gt 0 ]]; then
  shift
fi
case "$CORE_COMMAND" in
  help|-h|--help)
    usage
    exit 0
    ;;
  init|check-env|sync-env)
    if [[ $# -ne 0 ]]; then
      usage >&2
      exit 2
    fi
    exec python3 "$CORE_ROOT/tools/core_env.py" "$CORE_COMMAND" "$CORE_CONFIG"
    ;;
  init-minio)
    if [[ $# -ne 0 ]]; then
      usage >&2
      exit 2
    fi
    exec python3 "$CORE_ROOT/tools/init_minio.py" "$CORE_CONFIG"
    ;;
  init-redis)
    if [[ $# -ne 0 ]]; then
      usage >&2
      exit 2
    fi
    exec python3 "$CORE_ROOT/tools/init_redis.py" "$CORE_CONFIG"
    ;;
  build|up|down|config|ps|logs|exec|run|pull|stop|start|restart)
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac

if [[ ! -f "$CORE_CONFIG" ]]; then
  printf 'New core env file is missing: %s\nRun ./deploy.sh init first, or pass --env-file NEW_CORE_FILE.\n' "$CORE_CONFIG" >&2
  exit 2
fi
CORE_ENV_FILE="$(cd -- "$(dirname -- "$CORE_CONFIG")" && pwd)/$(basename -- "$CORE_CONFIG")"
export CORE_ENV_FILE
export COMPOSE_DISABLE_ENV_FILE=1

# Environment files created before the rename used the old project implicitly.
if [[ ! -v CORE_COMPOSE_PROJECT ]] &&
    ! grep -Eq '^[[:blank:]]*(export[[:blank:]]+)?CORE_COMPOSE_PROJECT[[:blank:]]*[:=]' "$CORE_ENV_FILE"; then
  export CORE_COMPOSE_PROJECT=zhiheng-core
fi

CORE_COMPOSE=(docker compose --env-file "$CORE_ENV_FILE" --file "$CORE_ROOT/compose.yaml")
if [[ "$CORE_ACR" == true ]]; then
  CORE_COMPOSE+=(--file "$CORE_ROOT/compose.acr.yaml")
fi

if [[ "$CORE_COMMAND" == up ]]; then
  exec "${CORE_COMPOSE[@]}" up --detach --wait "$@"
fi
exec "${CORE_COMPOSE[@]}" "$CORE_COMMAND" "$@"
