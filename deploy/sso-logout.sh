#!/usr/bin/env bash
# Logs every user out of the Keycloak realm `glroland.com` (ends all their sessions).
# Prompts for a Keycloak admin username and password (realm `master`). Accounts are not
# disabled: users can log in again right away.
#
#   ./deploy/sso-logout.sh
#
# Offline sessions (offline_access tokens) are not ended, and access tokens already issued
# can keep working until they expire in apps that only check the token signature.
#
# Env overrides (defaults in brackets):
#   KC_URL [https://evolved.home.glroland.com/sso]  REALM [glroland.com]  ADMIN_REALM [master]
set -euo pipefail

KC_URL="${KC_URL:-https://evolved.home.glroland.com/sso}"
REALM="${REALM:-glroland.com}"
ADMIN_REALM="${ADMIN_REALM:-master}"

die() { echo "ERROR: $*" >&2; exit 1; }
for c in curl python3; do command -v "$c" >/dev/null || die "$c not found"; done

echo "Keycloak: $KC_URL  (logging out ALL users of realm '$REALM')"
read -r -p "Admin username: " KC_USER
read -r -s -p "Admin password: " KC_PASS; echo
[[ -n $KC_USER && -n $KC_PASS ]] || die "username and password are required"

# The password goes through stdin and the token through a file descriptor, so neither
# shows up in the process list.
RESPONSE=$(printf '%s' "$KC_PASS" | curl -sS -X POST "$KC_URL/realms/$ADMIN_REALM/protocol/openid-connect/token" \
  --data-urlencode "username=$KC_USER" \
  --data-urlencode password@- \
  --data-urlencode grant_type=password \
  --data-urlencode client_id=admin-cli) || die "cannot reach $KC_URL"
unset KC_PASS

TOKEN=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("access_token",""))' <<<"$RESPONSE" 2>/dev/null || true)
[[ -n $TOKEN ]] || die "login failed: $RESPONSE"

TMP=$(mktemp); trap 'rm -f "$TMP"' EXIT
code=$(curl -sS -o "$TMP" -w '%{http_code}' -X POST "$KC_URL/admin/realms/$REALM/logout-all" \
  -H @<(printf 'Authorization: Bearer %s\n' "$TOKEN")) || die "logout request failed"
[[ $code == 2* ]] || die "logout-all returned HTTP $code: $(cat "$TMP")"

echo "All sessions in realm '$REALM' were ended."
# Keycloak also notifies clients that have an admin URL and reports any it could not reach.
[[ ! -s $TMP ]] || { echo "Client notification result:"; cat "$TMP"; echo; }
