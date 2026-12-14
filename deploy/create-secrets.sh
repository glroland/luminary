#!/usr/bin/env bash
# Creates/updates the Secrets the luminary Helm chart expects for the
# Postgres database, the photos backend (SMB/CIFS, etc.), and the
# OpenAI-compatible chat endpoint, in the "luminary" namespace of whatever
# OpenShift cluster `oc` is currently logged into.
#
# The secret names and key names here (DB_SECRET_NAME/database+username+
# password, PHOTOS_SECRET_NAME/username+password, OPENAI_SECRET_NAME/
# apiKey) must match deploy/helm/luminary/values.yaml's
# api.env.databaseCredentialsSecret / api.env.photosCredentialsSecret /
# api.env.openaiApiKeySecret and the secretKeyRef keys in
# charts/api/templates/deployment.yaml -- if you rename one, rename the
# other. The database+role themselves are provisioned separately via
# `make db`/`make db-create`/`db/` -- see the README's "Database" section.
#
# The database secret is always required. Its name/username/password
# prompts default to LUMINARY_DATABASE_NAME/_USER/_PASSWORD from the
# environment if set, else the "luminary" placeholder Makefile's
# LUMINARY_DATABASE_USER/_PASSWORD themselves default to (the database
# *name* has no single Makefile default worth reusing here -- make db
# creates luminary-dev/luminary-unittest, make db-create takes a name
# explicitly -- so it falls back to the same "luminary" placeholder
# instead) -- press enter to accept.
#
# The sign-in secret (luminary-auth-credentials) is always required while the
# chart's api.env.auth.enabled is true -- see docs/security.md. It holds a
# generated sessionSecret plus, depending on the sign-in method asked for
# first ("password" or "oidc"; it defaults to oidc when the secret already
# has an oidcClientSecret): adminPassword (+ optional guestPassword/
# editorPassword), or oidcClientSecret (the Keycloak client's secret; the
# shared passwords are not used with SSO and are then not stored). Prompts
# default to LUMINARY_ADMIN_PASSWORD/LUMINARY_GUEST_PASSWORD/
# LUMINARY_EDITOR_PASSWORD/LUMINARY_OIDC_CLIENT_SECRET from the environment.
#
# The photos-backend and OpenAI secrets are skipped (left blank, nothing
# created/touched) if you leave their first prompt empty -- e.g. a
# local/NFS photos backend or S3 via IAM role needs no credentials, and you
# may not be using the openai chat backend at all. Their prompts default to
# LUMINARY_PHOTOS_USERNAME/_PASSWORD/LUMINARY_OPENAI_API_KEY from the
# calling shell's environment, if set (the same env vars `make run-api`
# reads) -- press enter to accept. Unlike the database defaults above,
# these may be real secrets, so the password/API key prompts never echo
# the actual default value, only that one is available.
#
# If a secret already exists in the cluster, its current values are shown
# (in the clear) as the prompt defaults and take precedence over everything
# described above; the environment/placeholder defaults apply only to a
# secret that doesn't exist yet. At an optional prompt, enter "-" to clear
# a value that already exists.
set -euo pipefail

NAMESPACE="${NAMESPACE:-luminary}"
DB_SECRET_NAME="luminary-db-credentials"
PHOTOS_SECRET_NAME="luminary-photos-credentials"
OPENAI_SECRET_NAME="luminary-openai-credentials"
AUTH_SECRET_NAME="luminary-auth-credentials"

# Name/username aren't secrets, so these fall back to LUMINARY_DATABASE_
# NAME/_USER from the environment (e.g. already exported for `make
# db-create`) and are always echoed literally at the prompt. Both default
# to "luminary-prod" rather than the generic "luminary" placeholder
# LUMINARY_DATABASE_USER/_PASSWORD themselves default to in the Makefile --
# this script is normally run against a real prod database+role created
# via `make db-create`, and that's the name used in the examples here/in
# the README's "Database" section.
DB_DEFAULT_NAME="${LUMINARY_DATABASE_NAME:-luminary-prod}"
DB_DEFAULT_USERNAME="${LUMINARY_DATABASE_USER:-luminary-prod}"
# The password default is handled separately below: LUMINARY_DATABASE_
# PASSWORD from the environment *is* a real secret, so unlike the two
# above it must never be echoed, only the hardcoded "luminary" placeholder
# (when there's no environment override) is safe to show literally.
DB_PASSWORD_DEFAULT="${LUMINARY_DATABASE_PASSWORD:-}"

# Defaults for the photos-backend/OpenAI prompts below, pulled from the
# environment if the caller already has them set (e.g. sourced the same
# profile `make run-api` uses) -- empty if not set, which just means
# "blank to skip" at the prompt.
AUTH_ADMIN_PASSWORD_DEFAULT="${LUMINARY_ADMIN_PASSWORD:-}"
AUTH_GUEST_PASSWORD_DEFAULT="${LUMINARY_GUEST_PASSWORD:-}"
AUTH_EDITOR_PASSWORD_DEFAULT="${LUMINARY_EDITOR_PASSWORD:-}"
AUTH_OIDC_SECRET_DEFAULT="${LUMINARY_OIDC_CLIENT_SECRET:-}"
AUTH_MODE_DEFAULT="password"
PHOTOS_USERNAME_DEFAULT="${LUMINARY_PHOTOS_USERNAME:-}"
PHOTOS_PASSWORD_DEFAULT="${LUMINARY_PHOTOS_PASSWORD:-}"
OPENAI_API_KEY_DEFAULT="${LUMINARY_OPENAI_API_KEY:-}"

# `oc` on OpenShift, plain `kubectl` (e.g. k3s) otherwise.
if command -v oc >/dev/null 2>&1; then
  KUBECTL=oc
elif command -v kubectl >/dev/null 2>&1; then
  KUBECTL=kubectl
else
  echo "error: neither 'oc' nor 'kubectl' found on PATH" >&2
  exit 1
fi

if ! $KUBECTL get namespace >/dev/null 2>&1; then
  echo "error: cannot reach the cluster with '$KUBECTL' (log in / check your kubeconfig)" >&2
  exit 1
fi

echo "Target cluster: $($KUBECTL config view --minify -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null || echo unknown)"
echo "Target namespace: ${NAMESPACE}"
echo

if ! $KUBECTL get namespace "${NAMESPACE}" >/dev/null 2>&1; then
  echo "Namespace '${NAMESPACE}' does not exist, creating it."
  $KUBECTL create namespace "${NAMESPACE}"
fi

secret_exists() {
  $KUBECTL get secret "$1" --namespace "${NAMESPACE}" >/dev/null 2>&1
}

secret_field() {
  # $1=secret name $2=key -- decoded value, empty if the key is absent.
  $KUBECTL get secret "$1" --namespace "${NAMESPACE}" -o "jsonpath={.data.$2}" 2>/dev/null | base64 -d 2>/dev/null || true
}

# Defaults come from the cluster when the secret already exists (even for a
# key it lacks: an optional key that isn't set stays unset by default); the
# environment/placeholder defaults above are used only when there is no
# secret yet.
if secret_exists "${DB_SECRET_NAME}"; then
  echo "Found existing ${DB_SECRET_NAME}; its values are the defaults."
  DB_DEFAULT_NAME="$(secret_field "${DB_SECRET_NAME}" database)"
  DB_DEFAULT_USERNAME="$(secret_field "${DB_SECRET_NAME}" username)"
  DB_PASSWORD_DEFAULT="$(secret_field "${DB_SECRET_NAME}" password)"
fi
if secret_exists "${PHOTOS_SECRET_NAME}"; then
  echo "Found existing ${PHOTOS_SECRET_NAME}; its values are the defaults."
  PHOTOS_USERNAME_DEFAULT="$(secret_field "${PHOTOS_SECRET_NAME}" username)"
  PHOTOS_PASSWORD_DEFAULT="$(secret_field "${PHOTOS_SECRET_NAME}" password)"
fi
if secret_exists "${OPENAI_SECRET_NAME}"; then
  echo "Found existing ${OPENAI_SECRET_NAME}; its values are the defaults."
  OPENAI_API_KEY_DEFAULT="$(secret_field "${OPENAI_SECRET_NAME}" apiKey)"
fi
if secret_exists "${AUTH_SECRET_NAME}"; then
  echo "Found existing ${AUTH_SECRET_NAME}; its values are the defaults."
  AUTH_ADMIN_PASSWORD_DEFAULT="$(secret_field "${AUTH_SECRET_NAME}" adminPassword)"
  AUTH_GUEST_PASSWORD_DEFAULT="$(secret_field "${AUTH_SECRET_NAME}" guestPassword)"
  AUTH_EDITOR_PASSWORD_DEFAULT="$(secret_field "${AUTH_SECRET_NAME}" editorPassword)"
  AUTH_OIDC_SECRET_DEFAULT="$(secret_field "${AUTH_SECRET_NAME}" oidcClientSecret)"
fi
echo

prompt_with_default() {
  # $1=prompt label $2=var name $3=default $4=silent(1/0) -- enter accepts
  # the default, always echoed literally in the bracket (only for defaults
  # that are not real secrets, e.g. the DB dev placeholder below).
  local label="$1" var_name="$2" default="$3" silent="$4" value=""
  if [ "${silent}" = "1" ]; then
    read -r -s -p "${label} [${default}]: " value
    echo
  else
    read -r -p "${label} [${default}]: " value
  fi
  if [ -z "${value}" ]; then
    value="${default}"
  fi
  printf -v "${var_name}" '%s' "${value}"
}

prompt_optional_visible() {
  # $1=prompt label $2=var name $3=default (may be empty) -- enter accepts
  # the default; not silent, so only use for non-secret values.
  local label="$1" var_name="$2" default="$3" value="" bracket="blank to skip"
  if [ -n "${default}" ]; then
    bracket="${default}"
  fi
  read -r -p "${label} [${bracket}]: " value
  if [ -z "${value}" ]; then
    value="${default}"
  fi
  printf -v "${var_name}" '%s' "${value}"
}

prompt_secret() {
  # $1=prompt label $2=var name $3=default (may be empty) $4=required(1/0)
  # Enter accepts the default, which is shown in the bracket (fine in the
  # terminal). Typed input is not echoed. For an optional value, "-" clears
  # it (blank means "keep the default").
  local label="$1" var_name="$2" default="$3" required="$4" value="" bracket
  if [ -n "${default}" ]; then
    bracket="${default}"
    [ "${required}" = "1" ] || bracket="${bracket}; '-' to clear"
  elif [ "${required}" = "1" ]; then
    bracket="required"
  else
    bracket="blank to skip"
  fi
  while :; do
    read -r -s -p "${label} [${bracket}]: " value
    echo
    if [ -z "${value}" ]; then
      value="${default}"
    elif [ "${value}" = "-" ] && [ "${required}" != "1" ]; then
      value=""
    fi
    if [ -n "${value}" ] || [ "${required}" != "1" ]; then
      break
    fi
    echo "  (value cannot be empty)"
  done
  printf -v "${var_name}" '%s' "${value}"
}

echo "--- Database credentials (${DB_SECRET_NAME}, always required) ---"
prompt_with_default "Database name" DB_NAME "${DB_DEFAULT_NAME}" 0
prompt_with_default "Database username" DB_USERNAME "${DB_DEFAULT_USERNAME}" 0
if [ -n "${DB_PASSWORD_DEFAULT}" ]; then
  prompt_secret "Database password" DB_PASSWORD "${DB_PASSWORD_DEFAULT}" 1
else
  prompt_with_default "Database password" DB_PASSWORD "luminary" 1
fi
echo

echo "--- Photos backend credentials (${PHOTOS_SECRET_NAME}, blank to skip) ---"
prompt_optional_visible "Photos backend username" PHOTOS_USERNAME "${PHOTOS_USERNAME_DEFAULT}"
if [ -n "${PHOTOS_USERNAME}" ]; then
  prompt_secret "Photos backend password" PHOTOS_PASSWORD "${PHOTOS_PASSWORD_DEFAULT}" 1
fi
echo

echo "--- OpenAI-compatible chat endpoint credentials (${OPENAI_SECRET_NAME}, blank to skip) ---"
prompt_secret "OpenAI-compatible endpoint API key" OPENAI_API_KEY "${OPENAI_API_KEY_DEFAULT}" 0
echo

echo "--- Sign-in credentials (${AUTH_SECRET_NAME}, required while auth is enabled) ---"
[ -z "${AUTH_OIDC_SECRET_DEFAULT}" ] || AUTH_MODE_DEFAULT="oidc"
prompt_with_default "Sign-in method (oidc = Keycloak SSO, password = shared passwords)" AUTH_MODE "${AUTH_MODE_DEFAULT}" 0
case "${AUTH_MODE}" in
  oidc|password) ;;
  *) echo "error: the sign-in method must be 'oidc' or 'password'" >&2; exit 1 ;;
esac
AUTH_ADMIN_PASSWORD=""
AUTH_GUEST_PASSWORD=""
AUTH_EDITOR_PASSWORD=""
AUTH_OIDC_SECRET=""
if [ "${AUTH_MODE}" = "oidc" ]; then
  prompt_secret "Keycloak client secret (the Luminary client's Credentials tab)" AUTH_OIDC_SECRET "${AUTH_OIDC_SECRET_DEFAULT}" 1
  echo "Remember api.env.auth.mode=oidc and api.env.auth.oidc.issuer/clientId in the Helm values."
else
prompt_secret "Admin password" AUTH_ADMIN_PASSWORD "${AUTH_ADMIN_PASSWORD_DEFAULT}" 1
prompt_secret "Guest password (optional; blank = no guest password)" AUTH_GUEST_PASSWORD "${AUTH_GUEST_PASSWORD_DEFAULT}" 0
fi
if [ -n "${AUTH_GUEST_PASSWORD}" ] && [ "${AUTH_GUEST_PASSWORD}" = "${AUTH_ADMIN_PASSWORD}" ]; then
  echo "error: the guest password must differ from the admin password" >&2
  exit 1
fi
if [ "${AUTH_MODE}" = "password" ]; then
  prompt_secret "Editor password (optional; can correct face tags, blank = no editor password)" AUTH_EDITOR_PASSWORD "${AUTH_EDITOR_PASSWORD_DEFAULT}" 0
fi
if [ -n "${AUTH_EDITOR_PASSWORD}" ] && { [ "${AUTH_EDITOR_PASSWORD}" = "${AUTH_ADMIN_PASSWORD}" ] || [ "${AUTH_EDITOR_PASSWORD}" = "${AUTH_GUEST_PASSWORD}" ]; }; then
  echo "error: the editor password must differ from the admin and guest passwords" >&2
  exit 1
fi
# Signs session cookies. Generated here and kept if the secret already
# exists, so re-running this script doesn't sign everyone out; delete the
# secret (or its sessionSecret key) to rotate it.
AUTH_SESSION_SECRET="$($KUBECTL get secret "${AUTH_SECRET_NAME}" --namespace "${NAMESPACE}" -o jsonpath='{.data.sessionSecret}' 2>/dev/null | base64 -d 2>/dev/null || true)"
if [ -z "${AUTH_SESSION_SECRET}" ]; then
  # `|| true`: head closes the pipe after 48 chars, so tr dies of SIGPIPE
  # (141) and pipefail+set -e would otherwise abort the script silently.
  AUTH_SESSION_SECRET="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 48 || true)"
fi
echo

$KUBECTL create secret generic "${DB_SECRET_NAME}" \
  --namespace "${NAMESPACE}" \
  --from-literal=database="${DB_NAME}" \
  --from-literal=username="${DB_USERNAME}" \
  --from-literal=password="${DB_PASSWORD}" \
  --dry-run=client -o yaml | $KUBECTL apply -f -
echo "Created/updated ${DB_SECRET_NAME}"

if [ -n "${PHOTOS_USERNAME}" ]; then
  $KUBECTL create secret generic "${PHOTOS_SECRET_NAME}" \
    --namespace "${NAMESPACE}" \
    --from-literal=username="${PHOTOS_USERNAME}" \
    --from-literal=password="${PHOTOS_PASSWORD}" \
    --dry-run=client -o yaml | $KUBECTL apply -f -
  echo "Created/updated ${PHOTOS_SECRET_NAME}"
else
  echo "Skipped ${PHOTOS_SECRET_NAME} (no username given)"
fi

if [ -n "${OPENAI_API_KEY}" ]; then
  $KUBECTL create secret generic "${OPENAI_SECRET_NAME}" \
    --namespace "${NAMESPACE}" \
    --from-literal=apiKey="${OPENAI_API_KEY}" \
    --dry-run=client -o yaml | $KUBECTL apply -f -
  echo "Created/updated ${OPENAI_SECRET_NAME}"
else
  echo "Skipped ${OPENAI_SECRET_NAME} (no API key given)"
fi

# guestPassword/editorPassword are only written when one was given (the chart reads them as optional).
AUTH_SECRET_ARGS=(--from-literal=sessionSecret="${AUTH_SESSION_SECRET}")
if [ -n "${AUTH_ADMIN_PASSWORD}" ]; then
  AUTH_SECRET_ARGS+=(--from-literal=adminPassword="${AUTH_ADMIN_PASSWORD}")
fi
if [ -n "${AUTH_OIDC_SECRET}" ]; then
  AUTH_SECRET_ARGS+=(--from-literal=oidcClientSecret="${AUTH_OIDC_SECRET}")
fi
if [ -n "${AUTH_GUEST_PASSWORD}" ]; then
  AUTH_SECRET_ARGS+=(--from-literal=guestPassword="${AUTH_GUEST_PASSWORD}")
fi
if [ -n "${AUTH_EDITOR_PASSWORD}" ]; then
  AUTH_SECRET_ARGS+=(--from-literal=editorPassword="${AUTH_EDITOR_PASSWORD}")
fi
$KUBECTL create secret generic "${AUTH_SECRET_NAME}" \
  --namespace "${NAMESPACE}" \
  "${AUTH_SECRET_ARGS[@]}" \
  --dry-run=client -o yaml | $KUBECTL apply -f -
echo "Created/updated ${AUTH_SECRET_NAME}"

unset DB_NAME DB_USERNAME DB_PASSWORD PHOTOS_USERNAME PHOTOS_PASSWORD OPENAI_API_KEY AUTH_ADMIN_PASSWORD AUTH_GUEST_PASSWORD AUTH_EDITOR_PASSWORD AUTH_OIDC_SECRET AUTH_SESSION_SECRET AUTH_SECRET_ARGS

echo
echo "Done. These secret names match deploy/helm/luminary/values.yaml's"
echo "api.env.databaseCredentialsSecret, api.env.photosCredentialsSecret, and"
echo "api.env.openaiApiKeySecret -- no further values.yaml changes needed."
echo "Note the database name/username/password must also match whatever"
echo "'make db'/'make db-create'/db/create_db_and_user.sql actually provisioned."
