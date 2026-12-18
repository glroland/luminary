#!/usr/bin/env bash
# Puts the api and web images onto the k3s node's containerd store for a node
# that cannot reach the image registry (it sits in the DMZ). The charts use
# pullPolicy IfNotPresent, so pods then start without any pull. (The worker
# image is not loaded: Kubernetes never runs it.)
#
# The images come from Jenkins: the pipeline archives each build's
# `docker save` tarball (api/luminary-api-dockerimage.tar,
# web/luminary-web-dockerimage.tar), and the tag is the build number. This
# script asks for your Jenkins username and password, downloads each tarball
# from the job's artifact URL and streams it straight to the node over SSH (no
# container engine and no local copy needed), then imports it with
# `sudo k3s ctr` and tags it as <repository>/luminary-<name>:<build>, the
# name the chart expects. Nothing opens a network path to the node.
#
# Prompts (all up front, before the long downloads): Jenkins username/password,
# the SSH password (one shared connection) and the sudo password.
#
# Optional environment:
#   NODE_SSH         ssh target of the k3s node (default: evolved)
#   IMAGE_TAG        Jenkins build number to load (default: global.image.tag in
#                    values-k3s.yaml)
#   JENKINS_URL      default: http://build.home.glroland.com:8080 (plain HTTP:
#                    that port does not serve HTTPS)
#   JENKINS_JOB      job name, "folder/job" for a folder (default: luminary)
#   JENKINS_USER     username (asked if unset)
#   (the password is only ever read from the prompt)
# Jenkins keeps only the last 3 builds' artifacts (Jenkinsfile buildDiscarder).
set -euo pipefail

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

names=(luminary-api luminary-web)
artifacts=("api/luminary-api-dockerimage.tar" "web/luminary-web-dockerimage.tar")
for i in "${!names[@]}"; do
  echo "${names[$i]}: Jenkins build ${tag} -> ${NODE_SSH}..."
  jenkins_curl --progress-bar "${build_url}/artifact/${artifacts[$i]}" \
    | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "cat > '${remote_dir}/${names[$i]}.tar'"
  ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "test -s '${remote_dir}/${names[$i]}.tar'" \
    || { echo "error: ${names[$i]} tarball is empty" >&2; exit 1; }
done

# docker save names the image luminary-<name>:<build>; ctr stores that as
# docker.io/library/luminary-<name>:<build>. Tag it as the chart's reference.
# ctr has no progress bar, so the import runs in the background while an
# elapsed-time line ticks. The script runs as root, base64-encoded so no quoting
# layer can mangle it; its output is shown live and also saved to check below.
echo "Importing into k3s..."
remote_script='set -e
for name in NAMES; do
  f="REMOTE_DIR/$name.tar"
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
remote_script="${remote_script//NAMES/${names[*]}}"
remote_script="${remote_script//REMOTE_DIR/${remote_dir}}"
remote_script="${remote_script//TAG/${tag}}"
remote_script="${remote_script//REPO/${repository}}"
script_b64="$(printf '%s' "${remote_script}" | base64 | tr -d '\n')"
out_file="${CTL_DIR}/import.out"
printf '%s\n' "${sudo_password}" \
  | ssh "${SSH_OPTS[@]}" "${NODE_SSH}" "sudo -S -p '' sh -c \"\$(echo ${script_b64} | base64 -d)\"" \
  | tee "${out_file}"
present="$(tr -d '\r' <"${out_file}")"

for name in "${names[@]}"; do
  grep -qxF "${repository}/${name}:${tag}" <<<"${present}" \
    || { echo "error: ${repository}/${name}:${tag} is not on ${NODE_SSH} after import" >&2; exit 1; }
done
echo "Images ${tag} are on ${NODE_SSH}."
