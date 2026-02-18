#!/usr/bin/env bash
set -euo pipefail

APP_NAME="dns-block-scheduler"
APP_DIR="/opt/${APP_NAME}"
CONFIG_DIR="/etc/${APP_NAME}"
VAR_LIB_DIR="/var/lib/${APP_NAME}"
VAR_LOG_DIR="/var/log/${APP_NAME}"
CONFIG_PATH="${CONFIG_DIR}/config.yaml"
POLICY_PATH="${CONFIG_DIR}/policy.yaml"
DOMAIN_FILE="${VAR_LIB_DIR}/domains_block.txt"
COMPOSE_FILE="${APP_DIR}/deploy/docker-compose.yaml"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

require_root() {
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "[ERROR] install.sh must run as root (use sudo)." >&2
    exit 1
  fi
}

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "[ERROR] Missing required command: $1" >&2
    exit 1
  fi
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

  echo "[ERROR] docker compose (plugin or docker-compose) is required." >&2
  exit 1
}

sync_source_tree() {
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude '.git/' \
      --exclude '.venv/' \
      --exclude '__pycache__/' \
      --exclude '.pytest_cache/' \
      --exclude 'config.yaml' \
      --exclude 'policy.yaml' \
      --exclude 'domains_block.txt' \
      "${SOURCE_DIR}/" "${APP_DIR}/"
  else
    echo "[WARN] rsync not found; using tar copy fallback (no delete semantics)."
    mkdir -p "${APP_DIR}"
    tar -C "${SOURCE_DIR}" \
      --exclude='.git' \
      --exclude='.venv' \
      --exclude='__pycache__' \
      --exclude='.pytest_cache' \
      --exclude='config.yaml' \
      --exclude='policy.yaml' \
      --exclude='domains_block.txt' \
      -cf - . | tar -C "${APP_DIR}" -xf -
  fi
}

require_root
require_cmd docker

if ! docker info >/dev/null 2>&1; then
  echo "[ERROR] Docker daemon is not reachable. Start docker and retry." >&2
  exit 1
fi

echo "[INFO] Deploying ${APP_NAME} (Docker)"
echo "[INFO] Source dir: ${SOURCE_DIR}"

install -d -m 0755 "${APP_DIR}"
install -d -m 0750 "${CONFIG_DIR}"
install -d -m 0750 "${VAR_LIB_DIR}"
install -d -m 0750 "${VAR_LOG_DIR}"

sync_source_tree

if [[ ! -f "${CONFIG_PATH}" ]]; then
  install -m 0600 "${APP_DIR}/deploy/config.yaml.example" "${CONFIG_PATH}"
  echo "[INFO] Created ${CONFIG_PATH} from example."
fi

if [[ ! -f "${POLICY_PATH}" ]]; then
  install -m 0644 "${APP_DIR}/deploy/policy.yaml.example" "${POLICY_PATH}"
  echo "[INFO] Created ${POLICY_PATH} from example."
fi

chmod 0600 "${CONFIG_PATH}"
chmod 0644 "${POLICY_PATH}"

touch "${DOMAIN_FILE}"
chmod 0644 "${DOMAIN_FILE}"

if [[ ! -f "${COMPOSE_FILE}" ]]; then
  echo "[ERROR] Missing compose file: ${COMPOSE_FILE}" >&2
  exit 1
fi

docker_compose -f "${COMPOSE_FILE}" up -d --build

echo "[OK] Install complete."
docker_compose -f "${COMPOSE_FILE}" ps
echo "[INFO] Next: edit ${CONFIG_PATH} and ${POLICY_PATH}, then run:"
echo "       sudo bash scripts/update.sh"
