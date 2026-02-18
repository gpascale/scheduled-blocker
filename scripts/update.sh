#!/usr/bin/env bash
set -euo pipefail

APP_NAME="dns-block-scheduler"
APP_DIR="/opt/${APP_NAME}"
COMPOSE_FILE="${APP_DIR}/deploy/docker-compose.yaml"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

require_root() {
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "[ERROR] update.sh must run as root (use sudo)." >&2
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

if [[ ! -d "${APP_DIR}" ]]; then
  echo "[ERROR] ${APP_DIR} does not exist. Run scripts/install.sh first." >&2
  exit 1
fi

if [[ ! -f "${COMPOSE_FILE}" ]]; then
  echo "[ERROR] Missing compose file: ${COMPOSE_FILE}" >&2
  exit 1
fi

echo "[INFO] Updating ${APP_NAME} from ${SOURCE_DIR}"

sync_source_tree

docker_compose -f "${COMPOSE_FILE}" up -d --build

echo "[OK] Update complete."
docker_compose -f "${COMPOSE_FILE}" ps
echo "[INFO] Recent logs:"
docker_compose -f "${COMPOSE_FILE}" logs --tail 30 dns-block-scheduler
