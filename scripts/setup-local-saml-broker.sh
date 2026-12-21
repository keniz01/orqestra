#!/usr/bin/env bash
# Configure a local SAML broker for staging verification.
#
# Creates a second Keycloak realm acting as a SAML IdP, a SAML client for the
# orqestra realm broker, a test user, and the broker identity provider. The
# application stays OIDC-only; SAML terminates at Keycloak.
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
state_dir="${ORQESTRA_KEYCLOAK_STATE_DIR:-$project_root/.local/keycloak}"
project_name="${ORQESTRA_KEYCLOAK_PROJECT:-orqestra-keycloak}"
keycloak_port="${ORQESTRA_KEYCLOAK_PORT:-8180}"
idp_realm="${ORQESTRA_SAML_IDP_REALM:-saml-idp}"
idp_alias="${ORQESTRA_SAML_IDP_ALIAS:-saml-idp}"
broker_realm="${ORQESTRA_SAML_BROKER_REALM:-orqestra}"
keycloak_url="http://localhost:${keycloak_port}"

mkdir -p "$state_dir"
chmod 700 "$state_dir"
saml_password_file="$state_dir/saml-user-password"
if [[ ! -s "$saml_password_file" ]]; then
  umask 077
  openssl rand -hex 16 >"$saml_password_file"
fi
chmod 644 "$saml_password_file"
admin_password_file="${ORQESTRA_KEYCLOAK_ADMIN_PASSWORD_FILE:-$state_dir/admin-password}"

compose=(docker compose -p "$project_name" -f "$project_root/docker-compose.keycloak.yml")
kcadm() {
  "${compose[@]}" exec -T keycloak /opt/keycloak/bin/kcadm.sh "$@" 2>/dev/null
}

kcadm config credentials \
  --server http://127.0.0.1:8080 --realm master \
  --user "${ORQESTRA_KEYCLOAK_ADMIN_USERNAME:-admin}" \
  --password "$(cat "$admin_password_file")" >/dev/null

if ! kcadm get "realms/$idp_realm" >/dev/null; then
  kcadm create realms -s realm="$idp_realm" -s enabled=true >/dev/null
fi

broker_acs="${keycloak_url}/realms/${broker_realm}/broker/${idp_alias}/endpoint"
saml_client_id="${keycloak_url}/realms/${idp_realm}"
if ! kcadm get clients -r "$idp_realm" -q "clientId=$saml_client_id" |
  jq -e 'length > 0' >/dev/null; then
  kcadm create clients -r "$idp_realm" \
    -s clientId="$saml_client_id" \
    -s enabled=true \
    -s protocol=saml \
    -s "redirectUris=[\"$broker_acs\"]" \
    -s frontchannelLogout=true \
    -s "attributes={\"saml_assertion_consumer_url_post\":\"$broker_acs\",\"saml.client.signature\":\"false\",\"saml.force.post.binding\":\"true\",\"saml.server.signature\":\"true\",\"saml.assertion.signature\":\"true\"}" >/dev/null
fi

if ! kcadm get users -r "$idp_realm" -q username=saml-test |
  jq -e 'length > 0' >/dev/null; then
  kcadm create users -r "$idp_realm" \
    -s username=saml-test -s enabled=true -s email=saml@example.test \
    -s firstName=Saml -s lastName=Test -s emailVerified=true >/dev/null
  kcadm set-password -r "$idp_realm" --username saml-test \
    --new-password "$(cat "$saml_password_file")" >/dev/null
fi

token="$(curl -s -d client_id=admin-cli -d grant_type=password -d username=admin \
  --data-urlencode "password=$(cat "$admin_password_file")" \
  "${keycloak_url}/realms/master/protocol/openid-connect/token" | jq -r .access_token)"
admin_api="${keycloak_url}/admin/realms/${broker_realm}"
instance="$admin_api/identity-provider/instances/${idp_alias}"
exists="$(curl -s -o /dev/null -w '%{http_code}' \
  -H "Authorization: Bearer $token" "$instance")"
if [[ "$exists" != "200" ]]; then
  config="$(curl -s -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/json' \
    -d "{\"fromUrl\":\"${keycloak_url}/realms/${idp_realm}/protocol/saml/descriptor\",\"providerId\":\"saml\"}" \
    "$admin_api/identity-provider/import-config")"
  jq -n --argjson config "$config" --arg alias "$idp_alias" \
    '{alias:$alias, displayName:"Local SAML IdP", providerId:"saml", enabled:true, trustEmail:true, config:$config}' |
    curl -s -o /dev/null -H "Authorization: Bearer $token" \
      -H 'Content-Type: application/json' -d @- \
      "$admin_api/identity-provider/instances"
fi

curl -s -H "Authorization: Bearer $token" "$instance" |
  jq --arg base "${keycloak_url}/realms/${idp_realm}" \
    '.config.entityId=$base
     | .config.idpEntityId=$base
     | .config.singleSignOnServiceUrl=($base+"/protocol/saml")
     | .config.singleLogoutServiceUrl=($base+"/protocol/saml")
     | .config.metadataDescriptorUrl=($base+"/protocol/saml/descriptor")
     | .config.artifactResolutionServiceUrl=($base+"/protocol/saml/resolve")
     | del(.internalId)' >"$state_dir/saml-idp.json"
curl -s -o /dev/null -X PUT -H "Authorization: Bearer $token" \
  -H 'Content-Type: application/json' -d @"$state_dir/saml-idp.json" "$instance"
rm -f "$state_dir/saml-idp.json"

cat <<EOF
Local SAML broker is ready.
  Verify: python3 scripts/verify-saml-broker.py $saml_password_file
EOF
