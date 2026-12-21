#!/usr/bin/env bash
set -euo pipefail

# Generate (once) a local CA and a Temporal frontend server certificate.
# Private keys stay in the gitignored state directory and are never printed.

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
state_dir="${ORQESTRA_TEMPORAL_TLS_STATE_DIR:-$project_root/.local/temporal-tls}"
mkdir -p "$state_dir"
chmod 700 "$state_dir"

if [[ ! -s "$state_dir/ca.key" || ! -s "$state_dir/ca.crt" ]]; then
  umask 077
  openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 365 \
    -keyout "$state_dir/ca.key" -out "$state_dir/ca.crt" \
    -subj "/CN=orqestra-local-temporal-ca" 2>/dev/null
fi

if [[ ! -s "$state_dir/temporal.key" || ! -s "$state_dir/temporal.crt" ]]; then
  umask 077
  openssl req -newkey rsa:2048 -sha256 -nodes \
    -keyout "$state_dir/temporal.key" -out "$state_dir/temporal.csr" \
    -subj "/CN=temporal" 2>/dev/null
  printf 'subjectAltName=DNS:temporal,DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n' \
    >"$state_dir/temporal.ext"
  openssl x509 -req -in "$state_dir/temporal.csr" \
    -CA "$state_dir/ca.crt" -CAkey "$state_dir/ca.key" -CAcreateserial \
    -days 365 -sha256 -extfile "$state_dir/temporal.ext" \
    -out "$state_dir/temporal.crt" 2>/dev/null
  rm -f "$state_dir/temporal.csr" "$state_dir/temporal.ext"
fi

if [[ ! -s "$state_dir/client.key" || ! -s "$state_dir/client.crt" ]]; then
  umask 077
  openssl req -newkey rsa:2048 -sha256 -nodes \
    -keyout "$state_dir/client.key" -out "$state_dir/client.csr" \
    -subj "/CN=orqestra-temporal-client" 2>/dev/null
  printf 'extendedKeyUsage=clientAuth\n' >"$state_dir/client.ext"
  openssl x509 -req -in "$state_dir/client.csr" \
    -CA "$state_dir/ca.crt" -CAkey "$state_dir/ca.key" -CAcreateserial \
    -days 365 -sha256 -extfile "$state_dir/client.ext" \
    -out "$state_dir/client.crt" 2>/dev/null
  rm -f "$state_dir/client.csr" "$state_dir/client.ext"
fi

chmod 600 "$state_dir"/*.key
chmod 644 "$state_dir"/*.crt
openssl verify -CAfile "$state_dir/ca.crt" "$state_dir/temporal.crt" >/dev/null
openssl verify -purpose sslclient -CAfile "$state_dir/ca.crt" "$state_dir/client.crt" >/dev/null
printf 'Local Temporal TLS material is ready in %s.\n' "$state_dir"
