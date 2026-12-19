#!/usr/bin/env bash
# Deploys luminary to the "evolved" k3s cluster with Helm (values-k3s.yaml).
#
# The cluster's kubeconfig lives in the home-utils repo, looked up in order:
#   1. ~/Projects/github.com/home-utils/evolved/k3s/kubeconfigs/evolved
#   2. ../home-utils/evolved/k3s/kubeconfigs/evolved (relative to this repo)
# Override with KUBECONFIG_FILE=/path/to/kubeconfig.
#
# Sign-in is SSO (OIDC): the kubeconfig runs `kubectl oidc-login`, which opens
# a browser the first time (and whenever its cached token expires).
#
# Usage: deploy-k3s.sh [--force]
#   --force     send the images again even if the node has them (the node's copy
#               under that tag is removed first) and restart the pods, since
#               Helm alone doesn't when the tag is unchanged
#
# Optional environment:
#   NAMESPACE   target namespace (default: luminary)
#   RELEASE     Helm release name (default: luminary)
#   IMAGE_TAG   overrides global.image.tag from values-k3s.yaml
#   HELM_ARGS   extra args for helm, e.g. HELM_ARGS="--dry-run"
#   TIMEOUT     how long to wait for each Deployment's pods (default: 10m)
#   LOAD_IMAGES  on by default (set LOAD_IMAGES=0 to skip): first copy the api/web images onto the node over SSH
#               (load-images-k3s.sh: downloads that build's tarballs from Jenkins, so
#               the tag (global.image.tag in values-k3s.yaml, or IMAGE_TAG) is the
#               Jenkins build number; prompts for Jenkins, SSH
#               and sudo credentials). Needed
#               while the node cannot reach the image registry (DMZ).
#
# After the Helm upgrade it shows pod changes live until both Deployments have
# rolled out, and exits non-zero (with pod details) if one doesn't.
set -euo pipefail

for arg in "$@"; do
  case "${arg}" in
    --force) FORCE=1 ;;
    *) echo "usage: $0 [--force]" >&2; exit 2 ;;
  esac
done
if [ "${FORCE:-0}" = 1 ] && [ "${LOAD_IMAGES:-1}" != 1 ]; then
  echo "error: --force loads the images; don't combine it with LOAD_IMAGES=0" >&2
  exit 2
fi
export FORCE="${FORCE:-0}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CHART_DIR="${SCRIPT_DIR}/helm/luminary"
VALUES_FILE="${CHART_DIR}/values-k3s.yaml"
NAMESPACE="${NAMESPACE:-luminary}"
RELEASE="${RELEASE:-luminary}"
TIMEOUT="${TIMEOUT:-10m}"
KUBECONFIG_REL="home-utils/evolved/k3s/kubeconfigs/evolved"

find_kubeconfig() {
  if [ -n "${KUBECONFIG_FILE:-}" ]; then
    echo "${KUBECONFIG_FILE}"
    return
  fi
  local candidate
  for candidate in \
    "${HOME}/Projects/github.com/${KUBECONFIG_REL}" \
    "${REPO_DIR}/../${KUBECONFIG_REL}"; do
    if [ -f "${candidate}" ]; then
      echo "${candidate}"
      return
    fi
  done
  return 1
}

for tool in kubectl helm; do
  command -v "${tool}" >/dev/null 2>&1 || { echo "error: '${tool}' not found on PATH" >&2; exit 1; }
done
kubectl oidc-login --help >/dev/null 2>&1 || {
  echo "error: kubectl plugin 'oidc-login' (kubelogin) not found; install it, e.g. 'brew install kubelogin'" >&2
  exit 1
}

if ! KUBECONFIG="$(find_kubeconfig)"; then
  echo "error: kubeconfig not found. Looked in:" >&2
  echo "  ${HOME}/Projects/github.com/${KUBECONFIG_REL}" >&2
  echo "  ${REPO_DIR}/../${KUBECONFIG_REL}" >&2
  echo "Set KUBECONFIG_FILE to override." >&2
  exit 1
fi
export KUBECONFIG
echo "Using kubeconfig: ${KUBECONFIG}"

echo "Checking cluster access (SSO sign-in may open your browser)..."
if ! kubectl get namespace >/dev/null; then
  echo "error: cannot reach the cluster / sign-in failed" >&2
  exit 1
fi
echo "Cluster: $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
echo "Namespace: ${NAMESPACE}"

if ! kubectl get namespace "${NAMESPACE}" >/dev/null 2>&1; then
  echo "Namespace '${NAMESPACE}' does not exist; helm will create it."
  echo "note: the chart's Secrets don't exist yet, so run deploy/create-secrets.sh" >&2
  echo "      (with KUBECONFIG=${KUBECONFIG}) first or the api pod won't start." >&2
else
  missing=0
  for secret in luminary-db-credentials luminary-auth-credentials; do
    if ! kubectl get secret "${secret}" --namespace "${NAMESPACE}" >/dev/null 2>&1; then
      echo "warning: Secret '${secret}' missing in '${NAMESPACE}' (run deploy/create-secrets.sh)" >&2
      missing=1
    fi
  done
  [ "${missing}" -eq 0 ] || echo "Continuing; the api pod will not start until they exist." >&2
fi

if [ "${LOAD_IMAGES:-1}" = 1 ]; then
  case " ${HELM_ARGS:-} " in
    *" --dry-run"*) ;;
    *)
      if ! "${SCRIPT_DIR}/load-images-k3s.sh"; then
        echo "error: loading the images onto the node failed; not deploying" >&2
        exit 1
      fi
      echo
      # Pods from an earlier failed attempt sit in image-pull backoff (minutes
      # between retries) and would not notice the images just loaded. Delete
      # them; their ReplicaSet recreates them straight away.
      # (pods carry app.kubernetes.io/name, not .../instance, unlike Deployments)
      stuck="$(kubectl get pods --namespace "${NAMESPACE}" \
        -l "app.kubernetes.io/name=luminary" --no-headers 2>/dev/null \
        | awk '$3 == "ImagePullBackOff" || $3 == "ErrImagePull" {print $1}')"
      if [ -n "${stuck}" ]; then
        echo "Deleting pods stuck pulling images: ${stuck//$'\n'/ }"
        # shellcheck disable=SC2086
        kubectl delete pod --namespace "${NAMESPACE}" ${stuck} --wait=false
      fi
      echo "Images loaded; deploying with Helm..."
      ;;
  esac
fi

extra=()
[ -z "${IMAGE_TAG:-}" ] || extra+=(--set-string "global.image.tag=${IMAGE_TAG}")
# shellcheck disable=SC2206
extra+=(${HELM_ARGS:-})

helm upgrade --install "${RELEASE}" "${CHART_DIR}" \
  --namespace "${NAMESPACE}" --create-namespace \
  -f "${VALUES_FILE}" \
  ${extra[@]+"${extra[@]}"}   # bash 3.2 (macOS) + set -u: empty array is "unbound"

# A dry run changes nothing, so there is nothing to wait for.
case " ${HELM_ARGS:-} " in
  *" --dry-run"*) exit 0 ;;
esac

deployments="$(kubectl get deployments --namespace "${NAMESPACE}" \
  -l "app.kubernetes.io/instance=${RELEASE}" -o name)"
if [ -z "${deployments}" ]; then
  echo "error: no Deployments found for release '${RELEASE}' in '${NAMESPACE}'" >&2
  exit 1
fi

if [ "${FORCE}" = 1 ]; then
  case " ${HELM_ARGS:-} " in
    *" --dry-run"*) ;;
    *)
      echo "Restarting pods so they use the reloaded images..."
      # shellcheck disable=SC2086
      kubectl rollout restart ${deployments} --namespace "${NAMESPACE}"
      ;;
  esac
fi

echo
echo "Waiting for pods to start (up to ${TIMEOUT} per Deployment)..."
kubectl get pods --namespace "${NAMESPACE}" --watch &
watch_pid=$!
stop_watch() {
  kill "${watch_pid}" 2>/dev/null || true
  wait "${watch_pid}" 2>/dev/null || true
}
trap stop_watch EXIT

failed=()
for deployment in ${deployments}; do
  kubectl rollout status "${deployment}" --namespace "${NAMESPACE}" \
    --timeout="${TIMEOUT}" || failed+=("${deployment}")
done
stop_watch
trap - EXIT

echo
kubectl get pods,svc,ingress --namespace "${NAMESPACE}"

if [ "${#failed[@]}" -gt 0 ]; then
  echo >&2
  echo "error: rollout did not finish: ${failed[*]}" >&2
  echo "hint: for ImagePullBackOff on a node that can't reach the registry, rerun without LOAD_IMAGES=0" >&2
  kubectl describe pods --namespace "${NAMESPACE}" >&2 || true
  for deployment in "${failed[@]}"; do
    echo >&2
    echo "--- last log lines: ${deployment} ---" >&2
    kubectl logs "${deployment}" --namespace "${NAMESPACE}" --tail=50 >&2 || true
  done
  exit 1
fi
echo
echo "All pods are up."
