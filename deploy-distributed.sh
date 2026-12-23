#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
usage() {
  cat <<'USAGE'
Usage: ./deploy-distributed.sh --env-file NODE_ENV ROLE COMMAND [COMPOSE_ARGS...]

Roles: data, migration, worker, app
Commands: config, pull, up, migrate (migration role only), ps, logs, stop, down, exec

Use the existing deploy.sh to build the release images once and publish them.
Each distributed role starts only its own services using the published images.
Run with the same protected node environment file on every invocation.
USAGE
}

if [[ "${1:-}" == help || "${1:-}" == --help || "${1:-}" == -h ]]; then
  usage
  exit 0
fi
if [[ $# -lt 4 || "$1" != --env-file ]]; then
  usage >&2
  exit 2
fi
env_file="$(realpath -- "$2")"
role="$3"
command="$4"
shift 4
if [[ ! -f "$env_file" ]]; then
  printf 'Missing node environment file: %s\n' "$env_file" >&2
  exit 2
fi
case "$role" in
  data|migration|worker|app) ;;
  *) usage >&2; exit 2 ;;
esac

export COMPOSE_DISABLE_ENV_FILE=1
# The worker role includes the sandbox profile when the operator enables it.
compose=(docker compose --env-file "$env_file"
  --file "$root/deploy/core/compose.$role.yaml"
  --file "$root/deploy/distributed/compose.$role.yaml")
case "$command" in
  up)
    if [[ "$role" == migration ]]; then
      usage >&2
      exit 2
    fi
    # Builds belong to the release pipeline. Use matching release images on all nodes.
    if [[ "$role" == data ]]; then
      # The one-shot bucket initializer must complete, not remain running.
      "${compose[@]}" up --detach --wait --no-build "$@" postgres redis file-objects milvus
      exec "${compose[@]}" run --rm --no-deps --interactive=false -T file-objects-init
    fi
    exec "${compose[@]}" up --detach --wait --no-build "$@"
    ;;
  migrate)
    if [[ "$role" != migration ]]; then
      usage >&2
      exit 2
    fi
    exec "${compose[@]}" run --rm --no-deps --interactive=false -T migrator "$@"
    ;;
  config|pull|ps|logs|stop|down|exec)
    exec "${compose[@]}" "$command" "$@"
    ;;
  *) usage >&2; exit 2 ;;
esac
