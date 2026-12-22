#!/usr/bin/env bash
# Run the live archive/legal-hold tests against the local RustFS WORM store.
#
# RustFS sits on an internal Compose network, so this script starts a
# temporary nginx TCP forwarder on the same network and publishes a loopback
# port for the host-side test run.
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

: "${RUSTFS_ACCESS_KEY:?Set RUSTFS_ACCESS_KEY for the local WORM store}"
: "${RUSTFS_SECRET_KEY:?Set RUSTFS_SECRET_KEY for the local WORM store}"

export AWS_ACCESS_KEY_ID="$RUSTFS_ACCESS_KEY"
export AWS_SECRET_ACCESS_KEY="$RUSTFS_SECRET_KEY"
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"

network="${ORQESTRA_WORM_NETWORK:-orqestra-worm_backend}"
worm_host="${ORQESTRA_WORM_HOST:-worm}"
port="${ORQESTRA_TEST_ARCHIVE_FORWARD_PORT:-19000}"
name="orqestra-worm-test-forward"
image="nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10"

tmp_dir="$(mktemp -d)"
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

cat >"$tmp_dir/nginx.conf" <<EOF
events {}
stream {
  server {
    listen 9000;
    proxy_pass ${worm_host}:9000;
  }
}
EOF

docker rm -f "$name" >/dev/null 2>&1 || true
docker run -d --rm --name "$name" \
  --network "$network" \
  -p "127.0.0.1:${port}:9000" \
  -v "$tmp_dir/nginx.conf:/etc/nginx/nginx.conf:ro" \
  "$image" >/dev/null
# Port publishing is ignored while the only attached network is internal.
docker network connect bridge "$name" 2>/dev/null || true

for _ in $(seq 1 20); do
  if curl --silent --output /dev/null "http://127.0.0.1:${port}"; then
    break
  fi
  sleep 0.5
done

export ORQESTRA_TEST_ARCHIVE_ENDPOINT="http://127.0.0.1:${port}"
python_bin="${PYTHON:-}"
if [[ -z "$python_bin" ]]; then
  if [[ -x "$project_root/.venv/bin/python" ]]; then
    python_bin="$project_root/.venv/bin/python"
  else
    python_bin=python3
  fi
fi
"$python_bin" -m pytest tests/integration/test_archive_live.py "$@"
