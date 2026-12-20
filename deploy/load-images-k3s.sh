#!/usr/bin/env bash
# Puts the api and web images onto the k3s node's containerd store for a node
# that cannot reach the image registry (it sits in the DMZ). The charts use
# pullPolicy IfNotPresent, so pods then start without any pull. (The worker
# image is not loaded into k3s: Kubernetes never runs it; it goes to the node's
# podman/docker store, see below.)
#
# The images come from Jenkins: the pipeline archives each build's
# `docker save` tarball (api/luminary-api-dockerimage.tar,
# web/luminary-web-dockerimage.tar, api/luminary-worker-dockerimage.tar), and the tag is the build number. This
# script asks for your Jenkins username and password, downloads each tarball
# from the job's artifact URL and streams it straight to the node over SSH (no
# container engine and no local copy needed), then imports it with
# `sudo k3s ctr` and tags it as <repository>/luminary-<name>:<build>, the
# name the chart expects. Nothing opens a network path to the node.
#
# An image the node already has under this build's tag (k3s's store for api and
# web, WORKER_USER's podman or docker for the worker) is not sent again; with all three there,
# Jenkins isn't contacted or asked for at all.
#
# Prompts (all up front, before the long downloads): the SSH password (one shared
# connection), the sudo password and, if anything is missing, Jenkins
# username/password.
#
# Optional environment:
#   NODE_SSH         ssh target of the k3s node (default: evolved)
#   WORKER_USER      node user who gets the worker image and runs it (default: cloudsync)
#   DATA_DIR         where bin/luminary-worker.sh is copied on the node (default: /mnt/data)
#   IMAGE_TAG        Jenkins build number to load (default: global.image.tag in
#                    values-k3s.yaml)
#   JENKINS_URL      default: http://build.home.glroland.com:8080 (plain HTTP:
#                    that port does not serve HTTPS)
#   JENKINS_JOB      job name, "folder/job" for a folder (default: luminary)
#   JENKINS_USER     username (asked if unset)
#   (the password is only ever read from the prompt)
# --force (or FORCE=1) sends all three even if the node already has them, and
# removes the node's copy under this tag before loading the new one.
# Jenkins keeps only the last 3 builds' artifacts (Jenkinsfile buildDiscarder).
set -euo pipefail

for arg in "$@"; do
  case "${arg}" in
    --force) FORCE=1 ;;
    *) echo "usage: $0 [--force]" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VALUES_FILE="${SCRIPT_DIR}/helm/luminary/values-k3s.yaml"
NODE_SSH="${NODE_SSH:-evolved}"

repository="$(awk '/^ *repository:/ {print $2; exit}' "${VALUES_FILE}")"
tag="${IMAGE_TAG:-$(awk '/^ *tag:/ {gsub(/"/, "", $2); print $2; exit}' "${VALUES_FILE}")}"
[ -n "${repository}" ] && [ -n "${tag}" ] || { echo "error: cannot read image repository/tag from ${VALUES_FILE}" >&2; exit 1; }

ask() { # ask VAR "prompt" [silent]
  local var="$1" prompt="$2" value
  if [ "${3:-}" = silent ]; then read -r -s -p "${prompt}: " value </dev/tty; echo >&2
  else read -r -p "${prompt}: " value </dev/tty; fi
  printf -v "${var}" '%s' "${value}"
}

# One SSH connection (password asked once) shared by every ssh below.
CTL_DIR="$(mktemp -d)"
SSH_OPTS=(-o ControlMaster=auto -o "ControlPath=${CTL_DIR}/c" -o ControlPersist=yes)
remote_dir=""
cleanup() {
  [ -z "${remote_dir}" ] || ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "rm -rf '${remote_dir}'" 2>/dev/null || true
  ssh "${SSH_OPTS[@]}" -O exit "${NODE_SSH}" 2>/dev/null || true
  rm -rf "${CTL_DIR}"
}
trap cleanup EXIT
# Under set -e a failing command would otherwise end the script without a word.
trap 'echo "error: load-images-k3s.sh stopped at line ${LINENO} (exit $?)" >&2' ERR

echo "Connecting to ${NODE_SSH} (enter the SSH password if asked)..."
remote_dir="$(ssh "${SSH_OPTS[@]}" "${NODE_SSH}" 'mktemp -d')"

# Ask for sudo's password now and check it, not after the multi-GB downloads:
# a prompt left waiting that long times out ("sudo: timed out"). It is sent to
# `sudo -S` on stdin over the encrypted SSH connection, never on a command line.
ask sudo_password "sudo password on ${NODE_SSH}" silent
printf '%s\n' "${sudo_password}" | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "sudo -S -p '' true" \
  || { echo "error: sudo on ${NODE_SSH} rejected that password" >&2; exit 1; }

# api and web go into k3s's containerd; the worker (a command-line container,
# bin/luminary-worker.sh) goes into the node's podman/docker store instead.
names=(luminary-api luminary-web)
worker=luminary-worker
worker_user="${WORKER_USER:-cloudsync}"

engine="$(ssh "${SSH_OPTS[@]}" "${NODE_SSH}" 'command -v podman >/dev/null && echo podman || { command -v docker >/dev/null && echo docker; }' || true)"
[ -n "${engine}" ] || { echo "error: neither podman nor docker is installed on ${NODE_SSH} (needed for the worker image)" >&2; exit 1; }
if [ "${engine}" = podman ]; then store="${worker_user}'s podman"; else store="docker"; fi
ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "id -u '${worker_user}' >/dev/null 2>&1" \
  || { echo "error: user '${worker_user}' does not exist on ${NODE_SSH} (set WORKER_USER)" >&2; exit 1; }

# Runs a sh script on the node with eng() standing for the container engine that
# holds the worker image. Rootless podman keeps images per user, so there eng()
# is podman as ${worker_user}; docker's store is shared, so it is just docker.
# The script goes through sudo, base64-encoded so no quoting layer can mangle it.
node_engine() {
  local preamble b64
  if [ "${engine}" = podman ]; then
    preamble="cd /
u='${worker_user}'"'
home=$(getent passwd "$u" | cut -d: -f6)
run="/run/user/$(id -u "$u")"
eng() {
  if [ -d "$run" ]; then runuser -u "$u" -- env HOME="$home" XDG_RUNTIME_DIR="$run" podman "$@"
  else runuser -u "$u" -- env -u XDG_RUNTIME_DIR HOME="$home" podman "$@"; fi
}'
  else
    preamble='eng() { docker "$@"; }'
  fi
  b64="$(printf '%s\n%s\n' "${preamble}" "$1" | base64 | tr -d '\n')"
  printf '%s\n' "${sudo_password}" \
    | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "sudo -S -p '' sh -c \"\$(echo ${b64} | base64 -d)\""
}
if [ "${engine}" = docker ]; then
  ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "id -nG '${worker_user}' | tr ' ' '\n' | grep -qx docker" \
    || echo "warning: ${worker_user} is not in the docker group on ${NODE_SSH}, so it cannot run the worker" >&2
fi

# What is already there.
present="$(printf '%s\n' "${sudo_password}" \
  | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "sudo -S -p '' k3s ctr -n k8s.io images ls -q" | tr -d '\r')"
missing=""   # api/web images to send to k3s
for name in "${names[@]}"; do
  if [ "${FORCE:-0}" != 1 ] && grep -qxF "${repository}/${name}:${tag}" <<<"${present}"; then
    echo "${name}:${tag} is already in k3s, skipping."
  else
    missing="${missing} ${name}"
  fi
done
need_worker=1
if [ "${FORCE:-0}" != 1 ] && node_engine "eng image inspect '${repository}/${worker}:${tag}' >/dev/null 2>&1"; then
  need_worker=0
  echo "${worker}:${tag} is already in ${store}, skipping."
fi

if [ -n "${missing}" ] || [ "${need_worker}" = 1 ]; then
JENKINS_URL="${JENKINS_URL:-http://build.home.glroland.com:8080}"
JENKINS_URL="${JENKINS_URL%/}"
JENKINS_JOB="${JENKINS_JOB:-luminary}"
[ -n "${JENKINS_USER:-}" ] || ask JENKINS_USER "Jenkins username"
ask jenkins_password "Jenkins password (or API token) for ${JENKINS_USER}" silent

job_path=""
IFS=/ read -r -a job_parts <<<"${JENKINS_JOB}"
for part in "${job_parts[@]}"; do job_path+="/job/${part}"; done
build_url="${JENKINS_URL}${job_path}/${tag}"

# curl reads the credentials from a config on stdin, so they never appear in
# the process list.
jenkins_curl() {
  local escaped
  escaped="$(printf '%s:%s' "${JENKINS_USER}" "${jenkins_password}" | sed 's/\\/\\\\/g; s/"/\\"/g')"
  printf 'user = "%s"\n' "${escaped}" | curl --fail --show-error --location -K - "$@"
}

echo "Checking Jenkins build ${tag}..."
jenkins_curl --silent --output /dev/null "${build_url}/api/json" || {
  echo "error: cannot read ${build_url} (wrong URL/job/credentials, or build ${tag} was discarded)" >&2
  exit 1
}

  dl_names="${missing}"
  [ "${need_worker}" = 0 ] || dl_names="${dl_names} ${worker}"
  for name in ${dl_names}; do
    case "${name}" in
      luminary-web) artifact="web/${name}-dockerimage.tar" ;;
      *) artifact="api/${name}-dockerimage.tar" ;;
    esac
    echo "${name}: Jenkins build ${tag} -> ${NODE_SSH}..."
    jenkins_curl --progress-bar "${build_url}/artifact/${artifact}" \
      | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "cat > '${remote_dir}/${name}.tar'"
    ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "test -s '${remote_dir}/${name}.tar'" \
      || { echo "error: ${name} tarball is empty" >&2; exit 1; }
  done
fi

# docker save names the image luminary-<name>:<build>; ctr stores that as
# docker.io/library/luminary-<name>:<build>. Tag it as the chart's reference.
# ctr has no progress bar, so the import runs in the background while an
# elapsed-time line ticks. The script runs as root, base64-encoded so no quoting
# layer can mangle it; its output is shown live and also saved to check below.
import_missing() {
echo "Importing into k3s..."
remote_script='set -e
for name in NAMES; do
  f="REMOTE_DIR/$name.tar"
  if [ FORCEVALUE = 1 ]; then
    # Removed only now that the new tarball has arrived.
    for ref in "docker.io/library/$name:TAG" "REPO/$name:TAG" "$name:TAG"; do
      k3s ctr -n k8s.io images rm "$ref" >/dev/null 2>&1 || true
    done
    echo "$name: removed the old image"
  fi
  echo "$name: importing $(du -h "$f" | cut -f1) into k3s..."
  start=$(date +%s)
  k3s ctr -n k8s.io images import "$f" >/dev/null &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    printf "\r  ...%ss elapsed" "$(( $(date +%s) - start ))"
    sleep 2
  done
  wait "$pid"
  echo
  src=$(k3s ctr -n k8s.io images ls -q | grep -xE "(docker.io/library/)?$name:TAG" | head -1)
  [ -n "$src" ] || { echo "imported image $name:TAG not found" >&2; exit 1; }
  k3s ctr -n k8s.io images tag --force "$src" "REPO/$name:TAG"
  echo "$name: done in $(( $(date +%s) - start ))s"
done
echo "== images =="
k3s ctr -n k8s.io images ls -q'
remote_script="${remote_script//NAMES/${missing}}"
remote_script="${remote_script//FORCEVALUE/${FORCE:-0}}"
remote_script="${remote_script//REMOTE_DIR/${remote_dir}}"
remote_script="${remote_script//TAG/${tag}}"
remote_script="${remote_script//REPO/${repository}}"
script_b64="$(printf '%s' "${remote_script}" | base64 | tr -d '\n')"
out_file="${CTL_DIR}/import.out"
printf '%s\n' "${sudo_password}" \
  | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "sudo -S -p '' sh -c \"\$(echo ${script_b64} | base64 -d)\"" \
  | tee "${out_file}"
present="$(tr -d '\r' <"${out_file}")"
}
[ -z "${missing}" ] || import_missing

for name in "${names[@]}"; do
  grep -qxF "${repository}/${name}:${tag}" <<<"${present}" \
    || { echo "error: ${repository}/${name}:${tag} is not on ${NODE_SSH} after import" >&2; exit 1; }
done
echo "api and web images ${tag} are in k3s on ${NODE_SSH}."

# The worker image: load it into ${worker_user}'s podman (or docker), tagged
# <repository>/luminary-worker:<build> and :latest -- bin/luminary-worker.sh's
# default is :latest. The tarball is in the SSH user's private directory, so
# root opens it and hands it to the engine on stdin.
load_worker() {
echo "${worker}: loading into ${store} on ${NODE_SSH}..."
worker_script='set -e
if [ FORCEVALUE = 1 ]; then
  # No -f: a running worker keeps its image, and load moves the tags anyway.
  for ref in "REPO/WORKER:TAG" "REPO/WORKER:latest" "localhost/WORKER:TAG" "docker.io/library/WORKER:TAG"; do
    eng rmi "$ref" >/dev/null 2>&1 || true
  done
  echo "WORKER: removed the old image"
fi
eng load < "REMOTE_DIR/WORKER.tar" >/dev/null
src=$(eng images --format "{{.Repository}}:{{.Tag}}" | grep -xE "(localhost/|docker.io/library/)?WORKER:TAG" | head -1)
[ -n "$src" ] || { echo "loaded image WORKER:TAG not found" >&2; exit 1; }
eng tag "$src" "REPO/WORKER:TAG"
eng tag "$src" "REPO/WORKER:latest"
eng images --format "{{.Repository}}:{{.Tag}}" | grep -x "REPO/WORKER:\(TAG\|latest\)"'
worker_script="${worker_script//FORCEVALUE/${FORCE:-0}}"
worker_script="${worker_script//REMOTE_DIR/${remote_dir}}"
worker_script="${worker_script//WORKER/${worker}}"
worker_script="${worker_script//TAG/${tag}}"
worker_script="${worker_script//REPO/${repository}}"
node_engine "${worker_script}"
}
if [ "${need_worker}" = 1 ]; then
  load_worker
else
  # Keep :latest on the build being deployed.
  node_engine "eng tag '${repository}/${worker}:${tag}' '${repository}/${worker}:latest'"
fi
echo "Worker image ${repository}/${worker}:${tag} (and :latest) is in ${store} on ${NODE_SSH}."

# The script that runs that image goes alongside it: /mnt/data/luminary-worker.sh
# (DATA_DIR overrides /mnt/data). Written as your user if the directory allows,
# otherwise through sudo.
data_dir="${DATA_DIR:-/mnt/data}"
worker_sh="${SCRIPT_DIR}/../bin/luminary-worker.sh"
[ -f "${worker_sh}" ] || { echo "error: ${worker_sh} not found" >&2; exit 1; }
echo "Copying luminary-worker.sh to ${NODE_SSH}:${data_dir}..."
if ! ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "cat > '${data_dir}/luminary-worker.sh' && chmod 755 '${data_dir}/luminary-worker.sh'" <"${worker_sh}" 2>/dev/null; then
  { printf '%s\n' "${sudo_password}"; cat "${worker_sh}"; } \
    | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "sudo -S -p '' sh -c \"cat > '${data_dir}/luminary-worker.sh' && chmod 755 '${data_dir}/luminary-worker.sh'\""
fi
echo "Copied to ${NODE_SSH}:${data_dir}/luminary-worker.sh."

