#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

mode="local"
action="up"
mock_llm=false
use_temporal=false
use_embedding_worker=false
use_ministack=false
while (($#)); do
  case "$1" in
    --pull)
      mode="pull"
      ;;
    --mock-llm)
      mock_llm=true
      ;;
    --temporal)
      use_temporal=true
      ;;
    --embedding-worker)
      use_embedding_worker=true
      ;;
    --ministack)
      use_ministack=true
      ;;
    --full)
      use_temporal=true
      use_embedding_worker=true
      use_ministack=true
      ;;
    up|down|restart|status)
      action="$1"
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./scripts/deploy-staging.sh [up|down|restart|status]
       [--pull] [--mock-llm] [--temporal] [--embedding-worker] [--ministack] [--full]

With no --pull flag, build the control and web images from this checkout.
With --pull, use the immutable control and web images selected by
ORQESTRA_IMAGE_REGISTRY and ORQESTRA_IMAGE_TAG.
With --mock-llm, enable the optional deterministic local model provider.
With --temporal, add the Temporal overlay and the Temporal worker (set
ORQESTRA_WORKFLOW_BACKEND=temporal to make it authoritative).
With --embedding-worker, run the durable embedding job worker.
With --ministack, run the local AWS Secrets Manager emulator as a separate
project and point ORQESTRA_AWS_ENDPOINT_URL at it.
With --full, enable all three overlays so staging matches the production
service shape (only URLs, secrets, credentials, and config are substituted).
Set ORQESTRA_COMPOSE_OVERRIDE to layer an untracked local override file
(for example host loopback mappings or published ports).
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
if [[ "$use_temporal" == true ]]; then
  compose+=( -f docker-compose.wave2-temporal.yml --profile temporal-worker )
fi
compose_core=( "${compose[@]}" )
if [[ "$use_embedding_worker" == true ]]; then
  compose+=( --profile embedding-worker )
fi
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
if [[ -n "${ORQESTRA_COMPOSE_OVERRIDE:-}" ]]; then
  compose+=( -f "$ORQESTRA_COMPOSE_OVERRIDE" )
fi

ministack_compose=(docker compose -p orqestra-secrets -f docker-compose.wave2-secrets.yml)

case "$action" in
  up)
    "${compose[@]}" config --quiet
    if [[ "$use_temporal" == true ]]; then
      "$repo_root/scripts/setup-local-temporal-tls.sh"
    fi
    if [[ "$use_ministack" == true ]]; then
      "${ministack_compose[@]}" up -d --wait ministack
    fi
    if [[ "$mode" == "local" ]]; then
      "${compose[@]}" build control web
      if [[ "$use_temporal" == true ]]; then
        "${compose[@]}" build temporal-worker
      fi
      if [[ "$use_embedding_worker" == true ]]; then
        "${compose[@]}" build embedding-worker
      fi
    else
      "${compose[@]}" pull postgres control web
    fi
    if [[ "$mock_llm" == true ]]; then
      "${compose[@]}" build mock-llm
    fi
    if [[ "$use_embedding_worker" == true ]]; then
      # The embedding worker is a one-shot drain process, so it is started
      # after the long-running services are healthy instead of under --wait.
      "${compose_core[@]}" up -d --wait
      "${compose[@]}" up -d --no-deps embedding-worker
    else
      "${compose[@]}" up -d --wait
    fi
    ;;
  down)
    "${compose[@]}" down --remove-orphans
    if [[ "$use_ministack" == true ]]; then
      "${ministack_compose[@]}" down --remove-orphans
    fi
    exit 0
    ;;
  restart)
    "${compose[@]}" restart
    ;;
  status)
    "${compose[@]}" ps
    if [[ "$use_ministack" == true ]]; then
      "${ministack_compose[@]}" ps
    fi
    exit 0
    ;;
esac

"${compose[@]}" ps
curl --fail --silent --show-error "http://127.0.0.1:${ORQESTRA_WEB_PORT:-8080}/healthz" >/dev/null
"${compose[@]}" exec -T control python -c \
  'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=3)'
for _ in $(seq 1 30); do
  if "${compose[@]}" exec -T control python -c \
    'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=3)' \
    >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
"${compose[@]}" exec -T control python -c \
  'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=3)'
printf 'staging deployment is healthy at http://127.0.0.1:%s\n' "${ORQESTRA_WEB_PORT:-8080}"
