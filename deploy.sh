#!/usr/bin/env bash
set -euo pipefail

CORE_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CORE_CONFIG="${CORE_ENV_FILE:-$CORE_ROOT/deploy/core/.env.core}"

usage() {
  cat <<'USAGE'
Usage: ./deploy.sh [--env-file NEW_CORE_FILE] [--acr] [--idm] COMMAND [COMPOSE_ARGS...]

  init       Create fresh local HTTP configuration; never overwrite a file
  init-minio Add independent business MinIO credentials to an existing env file
  init-redis Add an independent Redis password to an existing env file
  build      Build only the new platform images
  up         Start the new platform in the background and wait for health
  down       Stop the new platform; keep persistent volumes
  config     Validate/render the new Compose configuration (contains secrets)
  ps|logs|exec|run|pull|stop|start|restart
             Forward to the isolated new Compose project

The default configuration is deploy/core/.env.core. Root .env is never loaded.
Use --idm to mount the approved Linux JDK and IDM SDK for organization sync on workers.
Use --acr to pull Linux x86_64 dependencies from Alibaba Cloud and build with the Tsinghua PyPI mirror.
Create an administrator explicitly: ./deploy.sh exec api daip create-admin --username admin
USAGE
}

CORE_ACR=false
CORE_IDM=false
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
    --idm)
      CORE_IDM=true
      shift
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
  init)
    if [[ $# -ne 0 ]]; then
      usage >&2
      exit 2
    fi
    python3 - "$CORE_CONFIG" <<'PY'
import base64
import os
from pathlib import Path
import secrets
import sys

target = Path(sys.argv[1]).expanduser().resolve()
target.parent.mkdir(parents=True, exist_ok=True)
content = f'''# Independent DAIP HTTP instance. Keep this file private.
CORE_COMPOSE_PROJECT=daip-core
CORE_DB_NAME=daip_core
CORE_DB_USER=daip_core
CORE_DB_PASSWORD={secrets.token_urlsafe(32)}
CORE_REDIS_PASSWORD={secrets.token_urlsafe(32)}
CORE_CREDENTIAL_KEY={base64.urlsafe_b64encode(os.urandom(32)).decode()}
CORE_GRAPH_DATABASE_URL=
CORE_VECTOR_ACCESS_KEY={secrets.token_urlsafe(24)}
CORE_VECTOR_SECRET_KEY={secrets.token_urlsafe(36)}
CORE_FILES_ROOT_USER={secrets.token_urlsafe(24)}
CORE_FILES_ROOT_PASSWORD={secrets.token_urlsafe(36)}
CORE_FILES_ACCESS_KEY={secrets.token_urlsafe(24)}
CORE_FILES_SECRET_KEY={secrets.token_urlsafe(36)}
CORE_FILES_BUCKET=daip-files
CORE_FILES_S3_ENDPOINT=http://file-objects:9000
CORE_FILES_S3_REGION=us-east-1
CORE_FILES_S3_TIMEOUT_SECONDS=30
CORE_FILES_CONSOLE_BIND=127.0.0.1
CORE_FILES_CONSOLE_PORT=19001
CORE_SANDBOX_API_KEY={secrets.token_urlsafe(36)}
CORE_SANDBOX_URL=http://host.docker.internal:19192
CORE_WEB_BIND=0.0.0.0
CORE_WEB_PORT=19080
CORE_COOKIE_SECURE=false
CORE_ALLOWED_ORIGINS=["http://127.0.0.1:19080"]
CORE_KNOWLEDGE_RERANK_BATCH_TOKENS=48000
CORE_PROVIDER_TIMEOUT_SECONDS=60
CORE_WORKER_QUEUE=daip:core:queue
CORE_BACKEND_IMAGE=daip-core-api:1.0.0
CORE_FRONTEND_IMAGE=daip-core-web:1.0.0
CORE_SANDBOX_RUNTIME_IMAGE=daip-workspace-runtime:0.2.0
CORE_SANDBOX_MANAGER_IMAGE=daip-sandbox-manager:1.2.1
'''
try:
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    raise SystemExit(f'Refusing to overwrite existing core configuration: {target}') from None
with os.fdopen(descriptor, 'w') as stream:
    stream.write(content)
print(f'Created independent local configuration: {target}')
PY
    exit 0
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
if [[ "$CORE_IDM" == true ]]; then
  CORE_COMPOSE+=(--file "$CORE_ROOT/compose.idm.yaml")
fi
if [[ "$CORE_ACR" == true ]]; then
  CORE_COMPOSE+=(--file "$CORE_ROOT/compose.acr.yaml")
fi

if [[ "$CORE_COMMAND" == up ]]; then
  exec "${CORE_COMPOSE[@]}" up --detach --wait "$@"
fi
exec "${CORE_COMPOSE[@]}" "$CORE_COMMAND" "$@"
