#!/usr/bin/env bash
# Create the dedicated staging Temporal namespace (idempotent).
set -euo pipefail

container="${ORQESTRA_TEMPORAL_CONTAINER:-orqestra-temporal-1}"
namespace="${ORQESTRA_TEMPORAL_NAMESPACE:-orqestra-staging}"
retention="${ORQESTRA_TEMPORAL_NAMESPACE_RETENTION:-24h}"

if docker exec "$container" temporal operator namespace describe \
  --namespace "$namespace" >/dev/null 2>&1; then
  printf 'Temporal namespace %s already exists.\n' "$namespace"
  exit 0
fi

docker exec "$container" temporal operator namespace create \
  --namespace "$namespace" \
  --retention "$retention" \
  --description "Orqestra staging namespace" >/dev/null
printf 'Created Temporal namespace %s (retention %s).\n' "$namespace" "$retention"
