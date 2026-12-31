#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

if [[ "$(uname -s)" != "Linux" ]]; then
  printf 'web01 deployment must run on Linux; use deploy-staging.sh locally.\n' >&2
  exit 1
fi

env_file="${WEB01_ENV_FILE:-$repo_root/.web01/web01.env}"
if [[ ! -r "$env_file" ]]; then
  printf 'Missing web01 environment file: %s\n' "$env_file" >&2
  exit 1
fi

while IFS= read -r line; do
  if [[ "$line" =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]]; then
    name="${BASH_REMATCH[1]}"
    if [[ -z "${!name+x}" ]]; then
      export "$name=${BASH_REMATCH[2]}"
    fi
  fi
done <"$env_file"

for command in docker curl; do
  command -v "$command" >/dev/null 2>&1 || {
    printf '%s is required on web01.\n' "$command" >&2
    exit 1
  }
done
docker info >/dev/null 2>&1 || {
  printf 'Docker is not available on web01.\n' >&2
  exit 1
}

project="${WEB01_COMPOSE_PROJECT:-orqestra-web01}"
app_hostname="${ORQESTRA_APP_HOSTNAME:-}"
[[ -n "$app_hostname" ]] || {
  printf 'ORQESTRA_APP_HOSTNAME is required in %s or the environment.\n' "$env_file" >&2
  exit 1
}
if [[ -z "${TEMPORAL_DB_PASSWORD:-}" && -r "${TEMPORAL_DB_PASSWORD_FILE:-}" ]]; then
  export TEMPORAL_DB_PASSWORD="$(cat "$TEMPORAL_DB_PASSWORD_FILE")"
fi
for image_var in ORQESTRA_CADDY_IMAGE ORQESTRA_OPENBAO_IMAGE \
  ORQESTRA_PROMETHEUS_IMAGE ORQESTRA_GRAFANA_IMAGE ORQESTRA_NODE_EXPORTER_IMAGE; do
  image_value="${!image_var:-}"
  if [[ ! "$image_value" =~ @sha256:[0-9a-fA-F]{64}$ ]]; then
    printf '%s must be pinned by a 64-character sha256 digest.\n' "$image_var" >&2
    exit 1
  fi
done
control_replicas=1
web_replicas=1
action=up
while (($#)); do
  case "$1" in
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
    up|openbao|down|restart|status)
      action="$1"
      ;;
    -h|--help)
      printf 'Usage: %s [up|openbao|down|restart|status] [--control-replicas N] [--web-replicas N]\n' "$0"
      exit 0
      ;;
    *)
      printf 'Usage: %s [up|openbao|down|restart|status] [--control-replicas N] [--web-replicas N]\n' "$0" >&2
      exit 2
      ;;
  esac
  shift
done
for replica_count in "$control_replicas" "$web_replicas"; do
  if [[ ! "$replica_count" =~ ^[1-9][0-9]*$ ]]; then
    printf 'Control and web replica counts must be positive integers.\n' >&2
    exit 2
  fi
done

compose=(
  docker compose
  --project-name "$project"
  --env-file "$env_file"
  -f docker-compose.yml
  -f docker-compose.keycloak.yml
  -f docker-compose.wave2-temporal.yml
  -f docker-compose.wave2-temporal-mtls.yml
  -f docker-compose.wave2-presidio.yml
  -f docker-compose.wave2-openmetadata.yml
  -f docker-compose.wave2-worm.yml
  -f docker-compose.web01.yml
  --profile temporal-worker
)
images_overlay="$repo_root/.web01/docker-compose.images.yml"
if [[ -r "$images_overlay" ]]; then
  compose+=( -f "$images_overlay" )
fi

scale_args=(--scale "control=$control_replicas" --scale "web=$web_replicas")

case "$action" in
  openbao)
    "${compose[@]}" config --quiet
    "${compose[@]}" up -d --wait openbao
    "${compose[@]}" ps openbao
    exit 0
    ;;
  up)
    "${compose[@]}" config --quiet
    "${compose[@]}" up -d --wait "${scale_args[@]}"
    ca_file="$(mktemp)"
    cleanup_ca() {
      rm -f "$ca_file"
    }
    trap cleanup_ca EXIT
    "${compose[@]}" cp caddy:/data/caddy/pki/authorities/local/root.crt "$ca_file"
    caddy_ca_file="${WEB01_CADDY_CA_FILE:-/srv/orqestra/certs/caddy-root.crt}"
    mkdir -p "$(dirname "$caddy_ca_file")"
    cp "$ca_file" "$caddy_ca_file"
    chmod 0644 "$caddy_ca_file"
    curl --fail --silent --show-error \
      --cacert "$ca_file" \
      --resolve "${app_hostname}:443:127.0.0.1" \
      "https://${app_hostname}/healthz" >/dev/null
    ;;
  down)
    "${compose[@]}" down --remove-orphans
    ;;
  restart)
    "${compose[@]}" restart
    ;;
  status)
    "${compose[@]}" ps
    ;;
esac

"${compose[@]}" ps
