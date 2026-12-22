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

# Optional authenticated scan: log in once through the deployment's OIDC flow
# and inject the resulting session cookie into every ZAP request. The cookie
# is written to the mounted report directory, never to the command line.
auth_args=()
curl_tls_args=()
if [[ -n "${ZAP_CA_CERT_FILE:-}" ]]; then
  [[ -r "$ZAP_CA_CERT_FILE" ]] || {
    printf 'ZAP_CA_CERT_FILE is not readable.\n' >&2
    exit 1
  }
  curl_tls_args+=(--cacert "$ZAP_CA_CERT_FILE")
fi
if [[ -n "${ZAP_AUTH_USER:-}" ]]; then
  : "${ZAP_AUTH_PASSWORD_FILE:?Set ZAP_AUTH_PASSWORD_FILE for an authenticated scan}"
  auth_base="${ZAP_AUTH_BASE_URL:-$target}"
  jar="$(mktemp)"
  login_html_file="$(mktemp)"
  final_url_file="$(mktemp)"
  trap 'rm -f "$jar" "$login_html_file" "$final_url_file"' EXIT
  if ! curl -s -c "$jar" -b "$jar" -L \
    "${curl_tls_args[@]}" \
    -o "$login_html_file" -w '%{url_effective}' \
    "$auth_base/auth/login" >"$final_url_file"; then
    printf 'ZAP auth: login request to %s failed\n' "$auth_base" >&2
    exit 1
  fi
  login_html="$(cat "$login_html_file")"
  final_url="$(cat "$final_url_file")"
  action="$(
    printf '%s' "$login_html" |
      grep -o 'action="[^"]*"' |
      head -1 |
      sed 's/^action="//; s/"$//' || true
  )"
  if [[ -z "$action" ]]; then
    printf 'ZAP auth: no login form at %s/auth/login (is the auth base host the same host as the OIDC redirect URI?)\n' "$auth_base" >&2
    exit 1
  fi
  action="$(
    ACTION="$action" BASE="$final_url" python3 -c \
      'from os import environ; from urllib.parse import urljoin; print(urljoin(environ["BASE"], environ["ACTION"]))'
  )"
  if ! curl -s -c "$jar" -b "$jar" -L "${curl_tls_args[@]}" -o /dev/null \
    --data-urlencode "username=$ZAP_AUTH_USER" \
    --data-urlencode "password=$(cat "$ZAP_AUTH_PASSWORD_FILE")" \
    --data-urlencode "credentialId=" \
    "$action"; then
    printf 'ZAP auth: credential submission to the identity provider failed\n' >&2
    exit 1
  fi
  cookie="$(
    awk 'NF >= 7 && $6 ~ /(^|__Host-)orqestra_(session|csrf)$/ {
      printf "%s=%s; ", $6, $7
    }' "$jar"
  )"
  if [[ "$cookie" != *"orqestra_session="* ]]; then
    printf 'ZAP auth: login did not yield a session\n' >&2
    exit 1
  fi
  if ! status="$(curl -s "${curl_tls_args[@]}" -o /dev/null -w '%{http_code}' \
    -b "$jar" "$auth_base/api/workflows")"; then
    printf 'ZAP auth: session check request failed\n' >&2
    exit 1
  fi
  if [[ "$status" != "200" ]]; then
    printf 'ZAP auth: session is not accepted by the target (HTTP %s)\n' "$status" >&2
    exit 1
  fi
  {
    printf 'replacer.full_list(0).description=auth-cookie\n'
    printf 'replacer.full_list(0).enabled=true\n'
    printf 'replacer.full_list(0).matchtype=REQ_HEADER\n'
    printf 'replacer.full_list(0).matchstr=Cookie\n'
    printf 'replacer.full_list(0).regex=false\n'
    printf 'replacer.full_list(0).replacement=%s\n' "$cookie"
  } >"$report_dir/auth.properties"
  chmod 600 "$report_dir/auth.properties"
  auth_args+=(-z "-configfile /zap/wrk/auth.properties")
fi

spider_args=()
if [[ "${ZAP_AJAX_SPIDER:-false}" == "true" ]]; then
  spider_args+=(-j)
fi

network_args=()
if [[ -n "${ZAP_NETWORK:-}" ]]; then
  network_args+=(--network "$ZAP_NETWORK")
else
  network_args+=(--add-host host.docker.internal:host-gateway)
fi
if [[ -n "${ZAP_STAGING_HOSTNAME:-}" ]]; then
  network_args+=(--add-host "$ZAP_STAGING_HOSTNAME:host-gateway")
fi
volume_args=()
if [[ -n "${ZAP_CA_CERT_FILE:-}" ]]; then
  volume_args+=(-v "$ZAP_CA_CERT_FILE:/tmp/caddy-root.crt:ro")
fi

# zap-baseline exits non-zero when FAIL-severity alerts are found; the two
# known informational warnings (Modern Web Application, Storable and
# Cacheable Content on public static assets) do not fail the scan.
docker run --rm \
  ${network_args[@]+"${network_args[@]}"} \
  ${volume_args[@]+"${volume_args[@]}"} \
  -v "$report_dir:/zap/wrk" \
  --entrypoint /bin/sh \
  "$zap_image" \
  -c '
    set -eu
    if [ -f /tmp/caddy-root.crt ]; then
      keytool -importcert -noprompt -trustcacerts \
        -alias orqestra-caddy-internal \
        -file /tmp/caddy-root.crt \
        -keystore /tmp/caddy-truststore.p12 \
        -storetype PKCS12 \
        -storepass changeit >/dev/null
      export JAVA_TOOL_OPTIONS="-Djavax.net.ssl.trustStore=/tmp/caddy-truststore.p12 -Djavax.net.ssl.trustStorePassword=changeit -Djavax.net.ssl.trustStoreType=PKCS12"
    fi
    exec zap-baseline.py "$@"
  ' \
  -- \
  -t "$target" \
  -c zap-baseline.conf \
  ${spider_args[@]+"${spider_args[@]}"} \
  ${auth_args[@]+"${auth_args[@]}"} \
  -r zap-report.html \
  -J zap-report.json
