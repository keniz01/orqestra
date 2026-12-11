#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

mode="local"
action="up"
mock_llm=false
while (($#)); do
  case "$1" in
    --pull)
      mode="pull"
      ;;
    --mock-llm)
      mock_llm=true
      ;;
    up|down|restart|status)
      action="$1"
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./scripts/deploy-staging.sh [up|down|restart|status] [--pull] [--mock-llm]

With no --pull flag, build the control and web images from this checkout.
With --pull, use the immutable control and web images selected by
ORQESTRA_IMAGE_REGISTRY and ORQESTRA_IMAGE_TAG.
With --mock-llm, enable the optional deterministic local model provider.
USAGE
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      exit 2
      ;;
  esac
  shift
done

if ! command -v docker >/dev/null 2>&1; then
  printf 'Docker CLI is required. Install and start Docker Desktop first.\n' >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  printf 'Docker Desktop is not running or is not accessible.\n' >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  printf 'Docker Compose v2 is required.\n' >&2
  exit 1
fi

compose=(docker compose -f docker-compose.yml)
if [[ "$mock_llm" == true ]]; then
  compose+=( --profile mock-llm )
fi
if [[ "$mode" == "pull" ]]; then
  : "${ORQESTRA_IMAGE_REGISTRY:?Set ORQESTRA_IMAGE_REGISTRY for --pull}"
  : "${ORQESTRA_IMAGE_TAG:?Set ORQESTRA_IMAGE_TAG for --pull}"
  : "${ORQESTRA_POSTGRES_DIGEST:?Set ORQESTRA_POSTGRES_DIGEST for --pull}"
  : "${ORQESTRA_CONTROL_DIGEST:?Set ORQESTRA_CONTROL_DIGEST for --pull}"
  : "${ORQESTRA_WEB_DIGEST:?Set ORQESTRA_WEB_DIGEST for --pull}"
  compose+=( -f docker-compose.prod.yml )
fi

case "$action" in
  up)
    "${compose[@]}" config --quiet
    if [[ "$mode" == "local" ]]; then
      "${compose[@]}" build control web
    else
      "${compose[@]}" pull postgres control web
    fi
    if [[ "$mock_llm" == true ]]; then
      "${compose[@]}" build mock-llm
    fi
    "${compose[@]}" up -d --wait
    ;;
  down)
    "${compose[@]}" down --remove-orphans
    exit 0
    ;;
  restart)
    "${compose[@]}" restart
    ;;
  status)
    "${compose[@]}" ps
    exit 0
    ;;
esac

"${compose[@]}" ps
curl --fail --silent --show-error "http://127.0.0.1:${ORQESTRA_WEB_PORT:-8080}/healthz" >/dev/null
"${compose[@]}" exec -T control python -c \
  'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=3)'
"${compose[@]}" exec -T control python -c \
  'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=3)'
printf 'staging deployment is healthy at http://127.0.0.1:%s\n' "${ORQESTRA_WEB_PORT:-8080}"
