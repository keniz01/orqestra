#!/usr/bin/env bash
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
client_secret_file="${ORQESTRA_KEYCLOAK_CLIENT_SECRET_FILE:-$state_dir/client-secret}"
test_password_file="${ORQESTRA_KEYCLOAK_TEST_PASSWORD_FILE:-$state_dir/test-user-password}"
make_secret "$admin_password_file"
make_secret "$client_secret_file"
make_secret "$test_password_file"

export ORQESTRA_KEYCLOAK_ADMIN_PASSWORD_FILE="$admin_password_file"
export ORQESTRA_KEYCLOAK_PORT="$keycloak_port"

compose() {
  docker compose -p "$project_name" -f "$compose_file" "$@"
}

compose config --quiet
compose up -d --force-recreate keycloak
wait_attempts="${ORQESTRA_KEYCLOAK_WAIT_ATTEMPTS:-60}"
for _ in $(seq 1 "$wait_attempts"); do
  if curl --fail --silent \
    "http://127.0.0.1:${keycloak_port}/realms/orqestra/.well-known/openid-configuration" \
    >/dev/null; then
    break
  fi
  sleep 1
done
curl --fail --silent \
  "http://127.0.0.1:${keycloak_port}/realms/orqestra/.well-known/openid-configuration" \
  >/dev/null
compose exec -T keycloak /opt/keycloak/bin/kcadm.sh config credentials \
  --server http://127.0.0.1:8080 \
  --realm master \
  --user "${ORQESTRA_KEYCLOAK_ADMIN_USERNAME:-admin}" \
  --password "$(cat "$admin_password_file")" >/dev/null

kcadm() {
  compose exec -T keycloak /opt/keycloak/bin/kcadm.sh "$@" 2>/dev/null
}

if ! kcadm get "realms/orqestra" >/dev/null; then
  echo "Keycloak did not import the orqestra realm." >&2
  exit 1
fi

if ! kcadm get "clients?clientId=orqestra-api" -r orqestra | jq -e 'length > 0' >/dev/null; then
  kcadm create clients -r orqestra \
    -s clientId=orqestra-api \
    -s enabled=true \
    -s protocol=openid-connect \
    -s publicClient=false \
    -s directAccessGrantsEnabled=true \
    -s standardFlowEnabled=true \
    -s 'redirectUris=["http://localhost:8080/auth/callback"]' \
    -s 'webOrigins=["http://localhost:8080"]' \
    -s secret="$(cat "$client_secret_file")" >/dev/null
else
  kcadm get "clients?clientId=orqestra-api" -r orqestra |
    jq -r '.[0].id' |
    while read -r existing_client_id; do
      kcadm get "clients/$existing_client_id/client-secret" -r orqestra |
        jq -r '.value' >"$client_secret_file"
    done
  chmod 644 "$client_secret_file"
fi

client_id="$(
  kcadm get "clients?clientId=orqestra-api" -r orqestra |
    jq -r '.[0].id'
)"

if ! kcadm get "roles/viewer" -r orqestra >/dev/null; then
  kcadm create roles -r orqestra -s name=viewer >/dev/null
fi

if ! kcadm get "users?username=orqestra-test" -r orqestra | jq -e 'length > 0' >/dev/null; then
  kcadm create users -r orqestra \
    -s username=orqestra-test \
    -s enabled=true \
    -s email=orqestra-test@localhost \
    -s emailVerified=true \
    -s firstName=Test \
    -s lastName=User \
    -s 'requiredActions=[]' >/dev/null
fi

user_id="$(
  kcadm get "users?username=orqestra-test" -r orqestra |
    jq -r '.[0].id'
)"
kcadm set-password -r orqestra --userid "$user_id" --new-password "$(cat "$test_password_file")" >/dev/null
kcadm update "users/$user_id" -r orqestra \
  -s enabled=true \
  -s emailVerified=true \
  -s firstName=Test \
  -s lastName=User \
  -s 'requiredActions=[]' >/dev/null
kcadm add-roles -r orqestra --uusername orqestra-test --rolename viewer >/dev/null

mapper_exists() {
  kcadm get "clients/$client_id/protocol-mappers/models" -r orqestra |
    jq -e --arg name "$1" 'any(.[]; .name == $name)' >/dev/null
}

if ! mapper_exists tenant_id; then
  kcadm create "clients/$client_id/protocol-mappers/models" -r orqestra \
    -s name=tenant_id \
    -s protocol=openid-connect \
    -s protocolMapper=oidc-hardcoded-claim-mapper \
    -s 'config."claim.name"=https://app.secure-db-access-gateway.org/tenant_id' \
    -s 'config."claim.value"=org-1' \
    -s 'config."jsonType.label"=String' \
    -s 'config."id.token.claim"=true' \
    -s 'config."access.token.claim"=true' \
    -s 'config."userinfo.token.claim"=true' >/dev/null
fi

if ! mapper_exists roles; then
  kcadm create "clients/$client_id/protocol-mappers/models" -r orqestra \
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

discovery_url="http://127.0.0.1:${keycloak_port}/realms/orqestra/.well-known/openid-configuration"
discovery="$(curl --fail --silent "$discovery_url")"
jq -e '.issuer and .authorization_endpoint and .token_endpoint and .jwks_uri' \
  <<<"$discovery" >/dev/null

token_response="$(
  curl --fail --silent --show-error \
    -X POST "http://127.0.0.1:${keycloak_port}/realms/orqestra/protocol/openid-connect/token" \
    --user "orqestra-api:$(cat "$client_secret_file")" \
    --data-urlencode grant_type=password \
    --data-urlencode username=orqestra-test \
    --data-urlencode "password=$(cat "$test_password_file")" \
    --data-urlencode scope=openid
)"
token_payload="$(
  jq -r '.id_token' <<<"$token_response" |
    cut -d. -f2 |
    tr '_-' '/+' |
    awk '{l=length($0)%4; if (l==2) $0=$0"=="; else if (l==3) $0=$0"="; print}' |
    base64 --decode 2>/dev/null
)"
jq -e \
  'def dotted($name): reduce ($name | split("."))[] as $part (.; .[$part]?);
   (."https://app.secure-db-access-gateway.org/tenant_id"
     // dotted("https://app.secure-db-access-gateway.org/tenant_id")) == "org-1"
   and ((."https://app.read-only-database-explorer.org/roles"
     // dotted("https://app.read-only-database-explorer.org/roles")) | index("viewer"))' \
  <<<"$token_payload" >/dev/null

token_kid() {
  curl --fail --silent --show-error \
    -X POST "http://127.0.0.1:${keycloak_port}/realms/orqestra/protocol/openid-connect/token" \
    --user "orqestra-api:$(cat "$client_secret_file")" \
    --data-urlencode grant_type=password \
    --data-urlencode username=orqestra-test \
    --data-urlencode "password=$(cat "$test_password_file")" \
    --data-urlencode scope=openid |
    jq -r '.id_token' |
    cut -d. -f1 |
    tr '_-' '/+' |
    awk '{l=length($0)%4; if (l==2) $0=$0"=="; else if (l==3) $0=$0"="; print}' |
    base64 --decode 2>/dev/null |
    jq -r '.kid'
}

realm_id="$(kcadm get realms/orqestra | jq -r '.id')"
rotated_key_name="rsa-generated-rotated"
pre_rotation_kid_file="$state_dir/pre-rotation-signing-kid"
rotated_key_id="$(
  kcadm get components -r orqestra |
    jq -r --arg name "$rotated_key_name" \
      '.[] | select(.name == $name) | .id' |
    head -n1
)"
if [[ -z "$rotated_key_id" ]]; then
  token_kid >"$pre_rotation_kid_file"
  kcadm create components -r orqestra \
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

pre_rotation_kid="$(cat "$pre_rotation_kid_file")"
rotated_kid="$(token_kid)"
if [[ "$rotated_kid" == "$pre_rotation_kid" ]]; then
  echo "Keycloak signing key did not rotate." >&2
  exit 1
fi
jwks="$(curl --fail --silent \
  "http://127.0.0.1:${keycloak_port}/realms/orqestra/protocol/openid-connect/certs")"
jq -e --arg kid "$rotated_kid" 'any(.keys[]; .kid == $kid)' <<<"$jwks" >/dev/null
jq -e --arg kid "$pre_rotation_kid" 'any(.keys[]; .kid == $kid)' <<<"$jwks" >/dev/null

printf 'Keycloak OIDC harness is ready at %s (realm: orqestra, client: orqestra-api, signing key rotated).\n' \
  "$discovery_url"
