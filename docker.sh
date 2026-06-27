#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/.env.docker"
COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.yml"
DEV_COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.dev.yml"

compose() {
  if docker compose version >/dev/null 2>&1; then
    docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" "$@"
  else
    echo "Docker Compose is not available. Install Docker Desktop or docker compose plugin." >&2
    exit 1
  fi
}

compose_dev() {
  if docker compose version >/dev/null 2>&1; then
    docker compose -f "${COMPOSE_FILE}" -f "${DEV_COMPOSE_FILE}" --env-file "${ENV_FILE}" "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose -f "${COMPOSE_FILE}" -f "${DEV_COMPOSE_FILE}" --env-file "${ENV_FILE}" "$@"
  else
    echo "Docker Compose is not available. Install Docker Desktop or docker compose plugin." >&2
    exit 1
  fi
}

require_env() {
  if [ ! -f "${ENV_FILE}" ]; then
    echo "Missing ${ENV_FILE}"
    echo "Copy .env.docker.example to .env.docker and update POSTGRES_PASSWORD/DATABASE_URL."
    exit 1
  fi
}

get_env() {
  local key="$1"
  local default_value="$2"
  local value=""
  if [ -f "${ENV_FILE}" ]; then
    value="$(awk -F= -v key="${key}" '$1 == key {print substr($0, index($0, "=") + 1); exit}' "${ENV_FILE}")"
  fi
  if [ -n "${value}" ]; then
    printf '%s' "${value}"
  else
    printf '%s' "${default_value}"
  fi
}

usage() {
  cat <<EOF
Docker helper

Usage: $(basename "$0") <command> [args]

Commands:
  up                 Build and start all services in the background
  up-dev             Build and start with source/static bind mounts
  down               Stop services, keep named volumes
  restart            Restart services
  build              Build images
  rebuild            Build images without cache
  ps                 Show service status
  logs [service]     Follow logs for all services or one service
  health             Show service status and probe API/Web URLs
  shell-api          Open a shell in the API container
  shell-db           Open psql in the Postgres container
  exec <svc> <cmd>   Execute a command in a service container
  clean              Stop services and remove named volumes/images after confirmation
  config             Render the production Compose config
  config-dev         Render the development Compose config
  help               Show this message
EOF
}

cmd="${1:-help}"
shift || true

case "${cmd}" in
  up)
    require_env
    compose up -d --build
    compose ps
    ;;
  up-dev)
    require_env
    compose_dev up -d --build
    compose_dev ps
    ;;
  down)
    require_env
    compose down
    ;;
  restart)
    require_env
    compose restart "$@"
    ;;
  build)
    require_env
    compose build "$@"
    ;;
  rebuild)
    require_env
    compose build --no-cache "$@"
    ;;
  ps)
    require_env
    compose ps
    ;;
  logs)
    require_env
    compose logs -f "$@"
    ;;
  health)
    require_env
    api_port="$(get_env API_PORT 8000)"
    web_port="$(get_env WEB_PORT 80)"
    compose ps
    echo
    echo "API health: http://127.0.0.1:${api_port}/health"
    curl -fsS "http://127.0.0.1:${api_port}/health" || true
    echo
    echo "Web health: http://127.0.0.1:${web_port}/health"
    curl -fsS "http://127.0.0.1:${web_port}/health" || true
    echo
    ;;
  shell-api)
    require_env
    compose exec api /bin/sh
    ;;
  shell-db)
    require_env
    db_user="$(get_env POSTGRES_USER ems)"
    db_name="$(get_env POSTGRES_DB ems)"
    compose exec postgres psql -U "${db_user}" -d "${db_name}"
    ;;
  exec)
    require_env
    compose exec "$@"
    ;;
  clean)
    require_env
    read -r -p "This removes containers, named volumes, and built images. Continue? (y/N) " answer
    if [[ "${answer}" =~ ^[Yy]$ ]]; then
      compose down -v --rmi local
    fi
    ;;
  config)
    require_env
    compose config
    ;;
  config-dev)
    require_env
    compose_dev config
    ;;
  help|--help|-h)
    usage
    ;;
  *)
    echo "Unknown command: ${cmd}" >&2
    usage
    exit 1
    ;;
esac
