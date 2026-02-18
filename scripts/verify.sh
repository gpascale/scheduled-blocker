#!/usr/bin/env bash
set -euo pipefail

APP_NAME="dns-block-scheduler"
APP_DIR="/opt/${APP_NAME}"
CONFIG_DIR="/etc/${APP_NAME}"
CONFIG_PATH="${CONFIG_DIR}/config.yaml"
POLICY_PATH="${CONFIG_DIR}/policy.yaml"
VAR_LIB_DIR="/var/lib/${APP_NAME}"
DOMAIN_FILE="${VAR_LIB_DIR}/domains_block.txt"
COMPOSE_FILE="${APP_DIR}/deploy/docker-compose.yaml"

failures=0

pass() {
  echo "[OK] $1"
}

fail() {
  echo "[FAIL] $1" >&2
  failures=$((failures + 1))
}

docker_compose() {
  if docker compose version >/dev/null 2>&1; then
    docker compose "$@"
    return
  fi

  if command -v docker-compose >/dev/null 2>&1; then
    docker-compose "$@"
    return
  fi

  fail "docker compose (plugin or docker-compose) is required"
  return 1
}

check_file_mode() {
  local path="$1"
  local mode="$2"

  if [[ ! -f "${path}" ]]; then
    fail "Missing file: ${path}"
    return
  fi

  local actual
  actual="$(stat -c '%a' "${path}" 2>/dev/null || true)"
  if [[ "${actual}" != "${mode}" ]]; then
    fail "${path} mode ${actual:-unknown}; expected ${mode}"
    return
  fi

  pass "${path} exists with mode ${mode}"
}

if [[ ! -f "${COMPOSE_FILE}" ]]; then
  fail "Missing compose file: ${COMPOSE_FILE}"
fi

check_file_mode "${CONFIG_PATH}" "600"
check_file_mode "${POLICY_PATH}" "644"

if [[ -f "${DOMAIN_FILE}" ]]; then
  pass "Domain output file exists: ${DOMAIN_FILE}"
else
  fail "Domain output file missing: ${DOMAIN_FILE}"
fi

if docker_compose -f "${COMPOSE_FILE}" ps --status running --services | grep -qx "dns-block-scheduler"; then
  pass "Container dns-block-scheduler is running"
else
  fail "Container dns-block-scheduler is not running"
fi

domains_path="$(awk -F': ' '/^domains_block_file_path:/ {print $2}' "${CONFIG_PATH}" | tr -d '"')"
if [[ -z "${domains_path}" ]]; then
  fail "domains_block_file_path missing from ${CONFIG_PATH}"
elif [[ "${domains_path}" != /* ]]; then
  fail "domains_block_file_path is not absolute: ${domains_path}"
elif [[ "${domains_path}" != "${VAR_LIB_DIR}" && "${domains_path}" != ${VAR_LIB_DIR}/* ]]; then
  fail "domains_block_file_path not under ${VAR_LIB_DIR}: ${domains_path}"
else
  pass "domains_block_file_path is absolute and under ${VAR_LIB_DIR}"
fi

if health_out="$(docker_compose -f "${COMPOSE_FILE}" exec -T dns-block-scheduler python cli.py --config /etc/dns-block-scheduler/config.yaml health 2>&1)"; then
  pass "CLI health check succeeded: ${health_out}"
else
  fail "CLI health check failed: ${health_out}"
fi

if state_out="$(docker_compose -f "${COMPOSE_FILE}" exec -T dns-block-scheduler python cli.py --config /etc/dns-block-scheduler/config.yaml get-state 2>&1)"; then
  pass "CLI get-state succeeded: ${state_out}"
else
  fail "CLI get-state failed: ${state_out}"
fi

if [[ ${failures} -gt 0 ]]; then
  echo "[ERROR] Verification failed with ${failures} issue(s)." >&2
  exit 1
fi

echo "[OK] Deployment verification passed."
