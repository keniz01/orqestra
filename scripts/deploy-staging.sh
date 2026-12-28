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
embedding_worker_replicas=1
control_replicas=1
web_replicas=1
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
    --embedding-worker-replicas)
      if (($# < 2)); then
        printf '%s requires a positive replica count.\n' "$1" >&2
        exit 2
      fi
      embedding_worker_replicas="$2"
      use_embedding_worker=true
      shift
      ;;
    --control-replicas)
      if (($# < 2)); then
        printf '%s requires a positive replica count.\n' "$1" >&2
        exit 2
      fi
      control_replicas="$2"
      shift
      ;;
    --web-replicas)
      if (($# < 2)); then
        printf '%s requires a positive replica count.\n' "$1" >&2
        exit 2
      fi
      web_replicas="$2"
      shift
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
       [--pull] [--mock-llm] [--temporal] [--embedding-worker]
       [--embedding-worker-replicas COUNT] [--ministack] [--full]
       [--control-replicas COUNT] [--web-replicas COUNT]

With no --pull flag, build the control and web images from this checkout.
With --pull, use the immutable control and web images selected by
ORQESTRA_IMAGE_REGISTRY and ORQESTRA_IMAGE_TAG.
With --mock-llm, enable the optional deterministic local model provider.
With --temporal, add the Temporal overlay and the Temporal worker (set
ORQESTRA_WORKFLOW_BACKEND=temporal to make it authoritative).
With --embedding-worker, run the durable embedding job worker.
With --embedding-worker-replicas COUNT, launch COUNT workers with explicit
shard indices (0 through COUNT-1); COUNT must not exceed the configured
organization count.
With --ministack, run the local AWS Secrets Manager emulator as a separate
project and point ORQESTRA_AWS_ENDPOINT_URL at it.
With --full, enable all three overlays so staging matches the production
service shape (only URLs, secrets, credentials, and config are substituted).
With --control-replicas COUNT and --web-replicas COUNT, scale the API and
frontend through Docker Compose; only the Caddy reverse proxy is published.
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

if [[ ! "$embedding_worker_replicas" =~ ^[1-9][0-9]*$ ]]; then
  printf 'Embedding worker replica count must be a positive integer.\n' >&2
  exit 2
fi
for replica_count in "$control_replicas" "$web_replicas"; do
  if [[ ! "$replica_count" =~ ^[1-9][0-9]*$ ]]; then
    printf 'Control and web replica counts must be positive integers.\n' >&2
    exit 2
  fi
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

compose=(docker compose -f docker-compose.yml -f docker-compose.staging.yml)
if [[ "$use_temporal" == true ]]; then
  compose+=( -f docker-compose.wave2-temporal.yml --profile temporal-worker )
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
: "${ORQESTRA_CADDY_IMAGE:?Set ORQESTRA_CADDY_IMAGE to a pinned image digest}"
if [[ -n "${ORQESTRA_COMPOSE_OVERRIDE:-}" ]]; then
  compose+=( -f "$ORQESTRA_COMPOSE_OVERRIDE" )
fi
compose_core=( "${compose[@]}" )
scale_args=(--scale "control=$control_replicas" --scale "web=$web_replicas")
if [[ "$use_embedding_worker" == true ]]; then
  compose+=( --profile embedding-worker )
fi

embedding_worker_name() {
  printf 'orqestra-embedding-worker-%s' "$1"
}

remove_embedding_worker_replicas() {
  local container
  while IFS= read -r container; do
    [[ -z "$container" ]] || docker rm -f "$container" >/dev/null 2>&1 || true
  done < <(docker ps -aq --filter 'name=orqestra-embedding-worker-')
}

remove_embedding_worker_service() {
  "${compose_core[@]}" rm -sf embedding-worker >/dev/null 2>&1 || true
  remove_embedding_worker_replicas
}

start_embedding_worker_replicas() {
  local index
  remove_embedding_worker_service
  for index in $(seq 0 "$((embedding_worker_replicas - 1))"); do
    "${compose[@]}" run -d --no-deps \
      --name "$(embedding_worker_name "$index")" \
      -e "ORQESTRA_EMBEDDING_SHARD_INDEX=$index" \
      -e "ORQESTRA_EMBEDDING_SHARD_COUNT=$embedding_worker_replicas" \
      embedding-worker
  done
}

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
      "${compose_core[@]}" up -d --wait "${scale_args[@]}"
      if ((embedding_worker_replicas == 1)); then
        remove_embedding_worker_replicas
        "${compose[@]}" up -d --no-deps embedding-worker
      else
        # Compose cannot assign a different shard index to each scaled
        # replica. Run named one-off containers so every worker gets an
        # explicit, non-overlapping shard assignment.
        start_embedding_worker_replicas
      fi
    else
      "${compose[@]}" up -d --wait "${scale_args[@]}"
    fi
    ;;
  down)
    "${compose[@]}" down --remove-orphans
    remove_embedding_worker_replicas
    if [[ "$use_ministack" == true ]]; then
      "${ministack_compose[@]}" down --remove-orphans
    fi
    exit 0
    ;;
  restart)
    if [[ "$use_embedding_worker" == true && "$embedding_worker_replicas" -gt 1 ]]; then
      for index in $(seq 0 "$((embedding_worker_replicas - 1))"); do
        docker restart "$(embedding_worker_name "$index")" >/dev/null
      done
    else
      "${compose[@]}" restart
    fi
    ;;
  status)
    "${compose[@]}" ps
    if [[ "$use_embedding_worker" == true && "$embedding_worker_replicas" -gt 1 ]]; then
      for index in $(seq 0 "$((embedding_worker_replicas - 1))"); do
        docker ps -a --filter "name=$(embedding_worker_name "$index")"
      done
    fi
    if [[ "$use_ministack" == true ]]; then
      "${ministack_compose[@]}" ps
    fi
    exit 0
    ;;
esac

"${compose[@]}" ps
curl --fail --silent --show-error "http://127.0.0.1:${ORQESTRA_STAGING_PORT:-8080}/healthz" >/dev/null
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
printf 'staging deployment is healthy at http://127.0.0.1:%s\n' "${ORQESTRA_STAGING_PORT:-8080}"
