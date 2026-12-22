#!/usr/bin/env bash
set -euo pipefail

: "${ZAP_TARGET_URL:?Set ZAP_TARGET_URL to the web01 HTTPS hostname}"
: "${ZAP_STAGING_HOSTNAME:?Set ZAP_STAGING_HOSTNAME to the exact approved web01 hostname}"
: "${ZAP_AUTH_USER:?Set ZAP_AUTH_USER to the dedicated staging scan user}"
: "${ZAP_AUTH_PASSWORD_FILE:?Set ZAP_AUTH_PASSWORD_FILE}"

case "$ZAP_TARGET_URL" in
  https://*)
    target_host="${ZAP_TARGET_URL#https://}"
    target_host="${target_host%%/*}"
    [[ "$target_host" == "$ZAP_STAGING_HOSTNAME" ]] || {
      printf 'Authenticated ZAP target must exactly match ZAP_STAGING_HOSTNAME.\n' >&2
      exit 1
    }
    ;;
  *)
    printf 'Authenticated web01 ZAP scans require an HTTPS target.\n' >&2
    exit 1
    ;;
esac

export ZAP_AUTH_BASE_URL="${ZAP_AUTH_BASE_URL:-$ZAP_TARGET_URL}"
if [[ "$ZAP_AUTH_BASE_URL" != "$ZAP_TARGET_URL" ]]; then
  printf 'Authenticated ZAP credentials must start from the approved staging target.\n' >&2
  exit 1
fi
exec "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/run-zap-baseline.sh"
