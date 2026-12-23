#!/usr/bin/env bash
# Provision two independent Keycloak realms for multi-tenant federation:
#   orqestra   -> tenant org-1 (client orqestra-api,   user orqestra-test)
#   orqestra-b -> tenant org-2 (client orqestra-api-b, user orqestra-test-b)
# Writes the server-owned tenant issuer registry to
# .local/keycloak/tenants.json (override with ORQESTRA_KEYCLOAK_TENANTS_FILE).
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
state_dir="${ORQESTRA_KEYCLOAK_STATE_DIR:-$project_root/.local/keycloak}"
compose_file="$project_root/docker-compose.keycloak.yml"
project_name="${ORQESTRA_KEYCLOAK_PROJECT:-orqestra-keycloak}"
keycloak_port="${ORQESTRA_KEYCLOAK_PORT:-8180}"

mkdir -p "$state_dir"
chmod 700 "$state_dir"

make_secret() {
  local path="$1"
  if [[ ! -s "$path" ]]; then
    umask 077
    openssl rand -hex 32 >"$path"
  fi
  chmod 644 "$path"
}

admin_password_file="${ORQESTRA_KEYCLOAK_ADMIN_PASSWORD_FILE:-$state_dir/admin-password}"
realm_a_secret_file="${ORQESTRA_KEYCLOAK_CLIENT_SECRET_FILE:-$state_dir/client-secret}"
realm_b_secret_file="${ORQESTRA_KEYCLOAK_CLIENT_B_SECRET_FILE:-$state_dir/client-secret-b}"
test_password_file="${ORQESTRA_KEYCLOAK_TEST_PASSWORD_FILE:-$state_dir/test-user-password}"
tenants_file="${ORQESTRA_KEYCLOAK_TENANTS_FILE:-$state_dir/tenants.json}"
make_secret "$admin_password_file"
make_secret "$realm_a_secret_file"
make_secret "$realm_b_secret_file"
make_secret "$test_password_file"

export ORQESTRA_KEYCLOAK_ADMIN_PASSWORD_FILE="$admin_password_file"
export ORQESTRA_KEYCLOAK_PORT="$keycloak_port"

compose() {
  docker compose -p "$project_name" -f "$compose_file" "$@"
}

discovery_url() {
  printf 'http://127.0.0.1:%s/realms/%s/.well-known/openid-configuration' \
    "$keycloak_port" "$1"
}

compose config --quiet
compose up -d --force-recreate keycloak
wait_attempts="${ORQESTRA_KEYCLOAK_WAIT_ATTEMPTS:-60}"
for _ in $(seq 1 "$wait_attempts"); do
  if curl --fail --silent "$(discovery_url orqestra)" >/dev/null; then
    break
  fi
  sleep 1
done
curl --fail --silent "$(discovery_url orqestra)" >/dev/null
# The host discovery check can succeed against the outgoing container while
# the recreated one is still starting, so retry the admin login until ready.
for attempt in $(seq 1 "$wait_attempts"); do
  if compose exec -T keycloak /opt/keycloak/bin/kcadm.sh config credentials \
    --server http://127.0.0.1:8080 \
    --realm master \
    --user "${ORQESTRA_KEYCLOAK_ADMIN_USERNAME:-admin}" \
    --password "$(cat "$admin_password_file")" >/dev/null 2>&1; then
    break
  fi
  if [[ "$attempt" -eq "$wait_attempts" ]]; then
    echo "Keycloak admin endpoint did not become ready." >&2
    exit 1
  fi
  sleep 1
done

kcadm() {
  compose exec -T keycloak /opt/keycloak/bin/kcadm.sh "$@" 2>/dev/null
}

if ! kcadm get "realms/orqestra" >/dev/null; then
  echo "Keycloak did not import the orqestra realm." >&2
  exit 1
fi

token_payload() {
  local realm="$1" client="$2" username="$3" secret_file="$4"
  curl --fail --silent --show-error \
    -X POST "http://127.0.0.1:${keycloak_port}/realms/${realm}/protocol/openid-connect/token" \
    --user "${client}:$(cat "$secret_file")" \
    --data-urlencode grant_type=password \
    --data-urlencode username="$username" \
    --data-urlencode "password=$(cat "$test_password_file")" \
    --data-urlencode scope=openid |
    jq -r '.id_token' |
    cut -d. -f2 |
    tr '_-' '/+' |
    awk '{l=length($0)%4; if (l==2) $0=$0"=="; else if (l==3) $0=$0"="; print}' |
    base64 --decode 2>/dev/null
}

token_kid() {
  local realm="$1" client="$2" username="$3" secret_file="$4"
  curl --fail --silent --show-error \
    -X POST "http://127.0.0.1:${keycloak_port}/realms/${realm}/protocol/openid-connect/token" \
    --user "${client}:$(cat "$secret_file")" \
    --data-urlencode grant_type=password \
    --data-urlencode username="$username" \
    --data-urlencode "password=$(cat "$test_password_file")" \
    --data-urlencode scope=openid |
    jq -r '.id_token' |
    cut -d. -f1 |
    tr '_-' '/+' |
    awk '{l=length($0)%4; if (l==2) $0=$0"=="; else if (l==3) $0=$0"="; print}' |
    base64 --decode 2>/dev/null |
    jq -r '.kid'
}

configure_realm() {
  local realm="$1" client="$2" username="$3" tenant="$4" role="$5"
  local secret_file="$6"

  if ! kcadm get "realms/$realm" >/dev/null; then
    kcadm create realms -s realm="$realm" -s enabled=true >/dev/null
  fi

  if ! kcadm get "clients?clientId=$client" -r "$realm" |
    jq -e 'length > 0' >/dev/null; then
    kcadm create clients -r "$realm" \
      -s clientId="$client" \
      -s enabled=true \
      -s protocol=openid-connect \
      -s publicClient=false \
      -s directAccessGrantsEnabled=true \
      -s standardFlowEnabled=true \
      -s 'redirectUris=["http://localhost:8080/auth/callback"]' \
      -s 'webOrigins=["http://localhost:8080"]' \
      -s secret="$(cat "$secret_file")" >/dev/null
  else
    local existing_client_id
    existing_client_id="$(
      kcadm get "clients?clientId=$client" -r "$realm" | jq -r '.[0].id'
    )"
    kcadm get "clients/$existing_client_id/client-secret" -r "$realm" |
      jq -r '.value' >"$secret_file"
    chmod 644 "$secret_file"
  fi

  local client_id
  client_id="$(kcadm get "clients?clientId=$client" -r "$realm" | jq -r '.[0].id')"

  if ! kcadm get "roles/$role" -r "$realm" >/dev/null; then
    kcadm create roles -r "$realm" -s name="$role" >/dev/null
  fi

  if ! kcadm get "users?username=$username" -r "$realm" |
    jq -e 'length > 0' >/dev/null; then
    kcadm create users -r "$realm" \
      -s username="$username" \
      -s enabled=true \
      -s email="$username@localhost" \
      -s emailVerified=true \
      -s firstName=Test \
      -s lastName=User \
      -s 'requiredActions=[]' >/dev/null
  fi

  local user_id
  user_id="$(kcadm get "users?username=$username" -r "$realm" | jq -r '.[0].id')"
  kcadm set-password -r "$realm" --userid "$user_id" \
    --new-password "$(cat "$test_password_file")" >/dev/null
  kcadm update "users/$user_id" -r "$realm" \
    -s enabled=true \
    -s emailVerified=true \
    -s firstName=Test \
    -s lastName=User \
    -s 'requiredActions=[]' >/dev/null
  kcadm add-roles -r "$realm" --uusername "$username" --rolename "$role" >/dev/null

  mapper_exists() {
    kcadm get "clients/$client_id/protocol-mappers/models" -r "$realm" |
      jq -e --arg name "$1" 'any(.[]; .name == $name)' >/dev/null
  }

  if ! mapper_exists tenant_id; then
    kcadm create "clients/$client_id/protocol-mappers/models" -r "$realm" \
      -s name=tenant_id \
      -s protocol=openid-connect \
      -s protocolMapper=oidc-hardcoded-claim-mapper \
      -s 'config."claim.name"=https://app.secure-db-access-gateway.org/tenant_id' \
      -s "config.\"claim.value\"=$tenant" \
      -s 'config."jsonType.label"=String' \
      -s 'config."id.token.claim"=true' \
      -s 'config."access.token.claim"=true' \
      -s 'config."userinfo.token.claim"=true' >/dev/null
  fi

  if ! mapper_exists roles; then
    kcadm create "clients/$client_id/protocol-mappers/models" -r "$realm" \
      -s name=roles \
      -s protocol=openid-connect \
      -s protocolMapper=oidc-usermodel-realm-role-mapper \
      -s 'config."claim.name"=https://app.read-only-database-explorer.org/roles' \
      -s 'config."jsonType.label"=String' \
      -s 'config."multivalued"=true' \
      -s 'config."id.token.claim"=true' \
      -s 'config."access.token.claim"=true' \
      -s 'config."userinfo.token.claim"=true' >/dev/null
  fi

  local discovery
  discovery="$(curl --fail --silent "$(discovery_url "$realm")")"
  jq -e '.issuer and .authorization_endpoint and .token_endpoint and .jwks_uri' \
    <<<"$discovery" >/dev/null

  jq -e \
    --arg tenant "$tenant" --arg role "$role" \
    'def dotted($name): reduce ($name | split("."))[] as $part (.; .[$part]?);
     (."https://app.secure-db-access-gateway.org/tenant_id"
       // dotted("https://app.secure-db-access-gateway.org/tenant_id")) == $tenant
     and ((."https://app.read-only-database-explorer.org/roles"
       // dotted("https://app.read-only-database-explorer.org/roles")) | index($role))' \
    <<<"$(token_payload "$realm" "$client" "$username" "$secret_file")" >/dev/null
}

verify_signing_key_rotation() {
  local realm="$1" client="$2" username="$3" secret_file="$4"
  local realm_id rotated_key_name pre_rotation_kid_file rotated_key_id
  realm_id="$(kcadm get "realms/$realm" | jq -r '.id')"
  rotated_key_name="rsa-generated-rotated"
  pre_rotation_kid_file="$state_dir/pre-rotation-signing-kid-$realm"
  if [[ "$realm" == orqestra && ! -f "$pre_rotation_kid_file" &&
    -f "$state_dir/pre-rotation-signing-kid" ]]; then
    cp "$state_dir/pre-rotation-signing-kid" "$pre_rotation_kid_file"
  fi
  rotated_key_id="$(
    kcadm get components -r "$realm" |
      jq -r --arg name "$rotated_key_name" \
        '.[] | select(.name == $name) | .id' |
      head -n1
  )"
  if [[ -z "$rotated_key_id" ]]; then
    token_kid "$realm" "$client" "$username" "$secret_file" >"$pre_rotation_kid_file"
    kcadm create components -r "$realm" \
      -s name="$rotated_key_name" \
      -s providerId=rsa-generated \
      -s providerType=org.keycloak.keys.KeyProvider \
      -s parentId="$realm_id" \
      -s 'config.priority=["200"]' \
      -s 'config.enabled=["true"]' \
      -s 'config.active=["true"]' \
      -s 'config.keyUse=["SIG"]' \
      -s 'config.algorithm=["RS256"]' \
      -s 'config.keySize=["2048"]' >/dev/null
  fi

  local pre_rotation_kid rotated_kid jwks
  pre_rotation_kid="$(cat "$pre_rotation_kid_file")"
  rotated_kid="$(token_kid "$realm" "$client" "$username" "$secret_file")"
  if [[ "$rotated_kid" == "$pre_rotation_kid" ]]; then
    echo "Keycloak signing key did not rotate for realm $realm." >&2
    exit 1
  fi
  jwks="$(curl --fail --silent \
    "http://127.0.0.1:${keycloak_port}/realms/${realm}/protocol/openid-connect/certs")"
  jq -e --arg kid "$rotated_kid" 'any(.keys[]; .kid == $kid)' <<<"$jwks" >/dev/null
  jq -e --arg kid "$pre_rotation_kid" 'any(.keys[]; .kid == $kid)' <<<"$jwks" >/dev/null
}

configure_realm orqestra orqestra-api orqestra-test org-1 viewer "$realm_a_secret_file"
configure_realm orqestra-b orqestra-api-b orqestra-test-b org-2 viewer "$realm_b_secret_file"
verify_signing_key_rotation orqestra orqestra-api orqestra-test "$realm_a_secret_file"
verify_signing_key_rotation orqestra-b orqestra-api-b orqestra-test-b "$realm_b_secret_file"

umask 077
jq -n \
  --arg issuer_a "http://127.0.0.1:${keycloak_port}/realms/orqestra" \
  --arg issuer_b "http://127.0.0.1:${keycloak_port}/realms/orqestra-b" \
  --arg secret_a "$(cat "$realm_a_secret_file")" \
  --arg secret_b "$(cat "$realm_b_secret_file")" \
  '{tenants: [
     {tenant_id: "org-1", issuer: $issuer_a, client_id: "orqestra-api", client_secret: $secret_a},
     {tenant_id: "org-2", issuer: $issuer_b, client_id: "orqestra-api-b", client_secret: $secret_b}
   ]}' >"$tenants_file"
chmod 600 "$tenants_file"

printf 'Keycloak federation harness ready: realms orqestra (org-1) and orqestra-b (org-2); registry: %s\n' \
  "$tenants_file"
