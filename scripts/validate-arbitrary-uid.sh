#!/usr/bin/env bash
# Validate that a Docker image runs correctly as an arbitrary, non-zero uid:gid.
#
# A Dockerfile is NOT complete until this passes. It builds (or uses) the image,
# runs it as a deliberately odd uid:gid (neither the image default nor 0), and
# checks that the app actually comes up — process identity, container health,
# no permission errors in the logs, and a real endpoint responding. Extend the
# APP-SPECIFIC section to drive a write path (create a record, write a file) so
# the runtime-writable directories are exercised too.
#
# Usage:
#   IMAGE=myapp:validate ./validate-arbitrary-uid.sh
#   IMAGE=myapp:validate HEALTH_PATH=/healthz PORT=18999 DATA_DIR=/var/lib/app \
#     RUN_ARGS="-e FOO=bar -v $PWD/config.yaml:/etc/app/config.yaml:ro" \
#     ./validate-arbitrary-uid.sh
#
# Set BUILD=1 (and optionally CONTEXT/DOCKERFILE/BUILD_ARGS) to build first.
set -euo pipefail

IMAGE="${IMAGE:?set IMAGE=<tag>}"
PORT="${PORT:-18999}"
HEALTH_PATH="${HEALTH_PATH:-/health}"
DATA_DIR="${DATA_DIR:-/var/lib/app}"   # the image's declared writable/data dir
RUN_ARGS="${RUN_ARGS:-}"               # extra docker run args (env, mounts)
CMD_ARGS="${CMD_ARGS:-}"               # args after the image (an --entrypoint override clears CMD)
NAME="arbuid-validate-$$"
VOL="${NAME}-data"

if [[ "${BUILD:-0}" == "1" ]]; then
  docker build \
    -f "${DOCKERFILE:-Dockerfile}" \
    ${BUILD_ARGS:-} \
    -t "$IMAGE" "${CONTEXT:-.}"
fi

# Deliberately random, non-standard, non-zero uid:gid.
U=$(( (RANDOM % 40000) + 20000 ))
G=$(( (RANDOM % 40000) + 20000 ))
echo "== validating $IMAGE as ${U}:${G} =="

cleanup() {
  docker rm -f "$NAME"  >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# shellcheck disable=SC2086
docker run -d --name "$NAME" --user "${U}:${G}" \
  -p "${PORT}:8080" -v "${VOL}:${DATA_DIR}" $RUN_ARGS "$IMAGE" $CMD_ARGS >/dev/null

fail() { echo "FAIL: $1" >&2; echo "--- last logs ---" >&2; docker logs --tail 40 "$NAME" 2>&1 >&2 || true; exit 1; }

# 1) Process really runs as the odd uid:gid.
id_line="$(docker exec "$NAME" id 2>/dev/null || true)"
echo "id: ${id_line:-<container not running>}"
echo "$id_line" | grep -q "uid=${U}" || fail "process is not running as uid ${U}"

# 2) Wait for health / startup (up to ~40s).
for _ in $(seq 1 40); do
  status="$(docker inspect -f '{{.State.Status}}' "$NAME" 2>/dev/null || echo missing)"
  health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$NAME" 2>/dev/null || echo none)"
  [[ "$status" == "restarting" || "$status" == "exited" ]] && fail "container $status (crash loop?)"
  [[ "$health" == "healthy" ]] && break
  curl -fsS "http://localhost:${PORT}${HEALTH_PATH}" >/dev/null 2>&1 && break
  sleep 1
done

# 3) No permission errors in the logs.
if docker logs "$NAME" 2>&1 | grep -iE 'permission denied|operation not permitted|unable to open|cannot create|read-only file system|EACCES'; then
  fail "permission errors in container logs"
fi

# 4) A real endpoint responds.
curl -fsS "http://localhost:${PORT}${HEALTH_PATH}" >/dev/null || fail "endpoint ${HEALTH_PATH} did not respond"

# 5) APP-SPECIFIC: the runtime dir is writable, and the relay reports
#    "starting" (its Forgejo URL is unreachable on purpose).
docker exec "$NAME" sh -c ': > '"$DATA_DIR"'/.arbuid-write-probe' \
  || fail "cannot write to $DATA_DIR as ${U}:${G}"
curl -fsS "http://localhost:${PORT}${HEALTH_PATH}" | grep -q '"status":"starting"' \
  || fail "health did not report status starting"

echo "PASS: $IMAGE runs as an arbitrary uid:gid (${U}:${G})"
