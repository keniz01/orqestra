#!/usr/bin/env bash
set -euo pipefail

# ZAP baseline scan against an isolated test deployment only.
# The target must never be staging or production: this script expects a
# loopback-published, throwaway stack with generated test credentials
# (see .github/workflows/zap-baseline.yml for the isolated boot sequence).

target="${ZAP_TARGET_URL:-http://host.docker.internal:18080}"
report_dir="${ZAP_REPORT_DIR:-$PWD/.local/zap/reports}"
zap_image="ghcr.io/zaproxy/zaproxy:stable@sha256:d0fa70b1d435b883ed66ab97f8b50a5406dc75e9fbaeef80a8884293c8f9437c"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$report_dir"
cp "$script_dir/zap-baseline.conf" "$report_dir/zap-baseline.conf"

network_args=()
if [[ -n "${ZAP_NETWORK:-}" ]]; then
  network_args+=(--network "$ZAP_NETWORK")
else
  network_args+=(--add-host host.docker.internal:host-gateway)
fi

# zap-baseline exits non-zero when FAIL-severity alerts are found; the two
# known informational warnings (Modern Web Application, Storable and
# Cacheable Content on public static assets) do not fail the scan.
docker run --rm \
  "${network_args[@]}" \
  -v "$report_dir:/zap/wrk" \
  "$zap_image" \
  zap-baseline.py \
  -t "$target" \
  -c zap-baseline.conf \
  -r zap-report.html \
  -J zap-report.json
