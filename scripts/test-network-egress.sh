#!/usr/bin/env bash
# Negative egress test for the local Compose topology.
#
# Proves deny-by-default between Compose network segments: a probe container
# attached to one segment can reach only the services that share it. Run with
# the staging stack up (default project "orqestra").
set -euo pipefail

project="${ORQESTRA_COMPOSE_PROJECT:-orqestra}"
control_image="${ORQESTRA_PROBE_IMAGE:-}"
if [[ -z "$control_image" ]]; then
  control_image="$(docker inspect "${project}-control-1" --format '{{.Config.Image}}')"
fi
failures=0

probe() {
  local network="$1" host="$2" port="$3"
  docker run --rm --network "$network" "$control_image" python -c '
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    socket.create_connection((host, port), timeout=2).close()
except OSError:
    print("denied")
else:
    print("allowed")
' "$host" "$port"
}

check() {
  local expected="$1" network="$2" host="$3" port="$4" actual
  actual="$(probe "$network" "$host" "$port")"
  if [[ "$actual" == "$expected" ]]; then
    printf 'PASS: %s -> %s:%s is %s\n' "$network" "$host" "$port" "$actual"
  else
    printf 'FAIL: %s -> %s:%s expected %s, got %s\n' \
      "$network" "$host" "$port" "$expected" "$actual" >&2
    failures=$((failures + 1))
  fi
}

check allowed "${project}_backend" postgres 5432
check denied "${project}_frontend" postgres 5432
check denied "${project}_frontend" temporal 7233
check allowed "${project}_temporal_api" temporal 7233

if (( failures > 0 )); then
  printf '%d egress expectation(s) failed\n' "$failures" >&2
  exit 1
fi
printf 'network egress segmentation passed\n'
