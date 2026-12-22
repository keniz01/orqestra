#!/usr/bin/env bash
# Generate, validate, and (optionally) probe a host-level default-deny egress
# policy for Linux staging hosts running nftables.
#
# Usage:
#   ./scripts/verify-egress-host.sh --allow HOST:PORT [--allow ...] [--apply]
#
# Without --apply the script only resolves destinations, renders the nftables
# ruleset, and validates it offline with `nft -c` when nft is available.
# With --apply it installs the ruleset, probes every allowed destination plus a
# documentation-address deny probe, and flushes the table on exit unless
# --keep is passed. macOS has no nftables; a pf equivalent is printed for
# local development only (see docs/network-egress-allowlist.md).
set -euo pipefail

allows=()
apply=false
keep=false
while (($# > 0)); do
  case "$1" in
    --allow)
      allows+=("$2")
      shift 2
      ;;
    --apply)
      apply=true
      shift
      ;;
    --keep)
      keep=true
      shift
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if ((${#allows[@]} == 0)); then
  echo "At least one --allow HOST:PORT is required." >&2
  exit 2
fi

resolve() {
  local host="$1"
  if [[ "$host" =~ ^[0-9.]+$ ]]; then
    printf '%s' "$host"
    return
  fi
  python3 - "$host" <<'PY'
import socket
import sys

print(socket.gethostbyname(sys.argv[1]))
PY
}

if [[ "$EUID" -eq 0 ]]; then
  nft_cmd=(nft)
else
  if ! sudo -n true 2>/dev/null; then
    echo "nftables operations need root or passwordless sudo." >&2
    exit 1
  fi
  nft_cmd=(sudo -n nft)
fi

tmp_dir="$(mktemp -d)"
table="orqestra_egress"
ruleset="$tmp_dir/egress.nft"
addresses=()
for entry in "${allows[@]}"; do
  host="${entry%:*}"
  port="${entry##*:}"
  if [[ -z "$host" || ! "$port" =~ ^[0-9]+$ ]]; then
    echo "Invalid allow entry: $entry (expected HOST:PORT)" >&2
    exit 2
  fi
  address="$(resolve "$host")"
  addresses+=("$host:$port:$address")
done

{
  echo "table inet $table {"
  echo "  chain output {"
  echo "    type filter hook output priority 0; policy drop;"
  echo '    oifname "lo" accept'
  echo "    ct state established,related accept"
  for entry in "${addresses[@]}"; do
    host="${entry%%:*}"
    rest="${entry#*:}"
    port="${rest%%:*}"
    address="${rest##*:}"
    echo "    # $host:$port"
    echo "    ip daddr $address tcp dport $port accept"
  done
  echo '    log prefix "orqestra-egress-drop " level warn'
  echo "  }"
  echo "}"
} >"$ruleset"

echo "Rendered ruleset: $ruleset"
cat "$ruleset"

if command -v nft >/dev/null 2>&1; then
  "${nft_cmd[@]}" -c -f "$ruleset" && echo "nftables validation passed."
else
  echo "nft not found: ruleset generated but not validated (Linux host required)."
fi

cat <<'EOF'

macOS development equivalent (pf), not staging enforcement:
  cat >/tmp/orqestra-egress.pf <<PF
  pass out quick on lo0 all
  pass out quick proto tcp to <allowlisted addresses> port <allowlisted ports>
  block drop out all
  PF
  sudo pfctl -f /tmp/orqestra-egress.pf

The pf path is for local sanity checks only; F-19 evidence must come from the
Linux staging host running nftables.
EOF

if [[ "$apply" != true ]]; then
  rm -rf "$tmp_dir"
  exit 0
fi

if ! command -v nft >/dev/null 2>&1; then
  echo "--apply requires nftables on a Linux host." >&2
  rm -rf "$tmp_dir"
  exit 1
fi

watchdog_pid=""
watchdog_seconds="${ORQESTRA_EGRESS_WATCHDOG_SECONDS:-120}"
cleanup() {
  if [[ -n "$watchdog_pid" ]]; then
    kill "$watchdog_pid" >/dev/null 2>&1 || true
  fi
  if [[ "$keep" != true ]]; then
    "${nft_cmd[@]}" delete table inet "$table" >/dev/null 2>&1 || true
  fi
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

"${nft_cmd[@]}" -f "$ruleset"
if [[ "$keep" != true ]]; then
  # Survive a dropped SSH session: flush the table even if this shell dies.
  nohup bash -c "sleep $watchdog_seconds; ${nft_cmd[*]} delete table inet $table" \
    >/dev/null 2>&1 &
  watchdog_pid=$!
fi

probe() {
  local host="$1" port="$2" expected="$3" result
  result="$(python3 - "$host" "$port" <<'PY'
import socket
import sys

try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2).close()
except OSError:
    print("denied")
else:
    print("allowed")
PY
)"
  if [[ "$result" == "$expected" ]]; then
    printf 'PASS: %s:%s is %s\n' "$host" "$port" "$result"
    return 0
  fi
  printf 'FAIL: %s:%s expected %s, got %s\n' "$host" "$port" "$expected" "$result" >&2
  return 1
}

failures=0
for entry in "${addresses[@]}"; do
  host="${entry%%:*}"
  rest="${entry#*:}"
  port="${rest%%:*}"
  probe "$host" "$port" allowed || failures=$((failures + 1))
done
probe 192.0.2.1 9 denied || failures=$((failures + 1))

if ((failures > 0)); then
  printf '%d egress expectation(s) failed\n' "$failures" >&2
  exit 1
fi
echo "Host-level egress enforcement verified."
