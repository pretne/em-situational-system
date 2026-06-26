#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/.env.docker"
COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.yml"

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

require_env() {
  if [ ! -f "${ENV_FILE}" ]; then
    echo "Missing ${ENV_FILE}"
    echo "Copy .env.docker.example to .env.docker and update POSTGRES_PASSWORD/DATABASE_URL."
    exit 1
  fi
}

usage() {
  cat <<EOF
Docker helper

Usage: $(basename "$0") <command> [args]

Commands:
  up                 Build and start all services in the background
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
  config             Render the merged Compose config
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
    compose ps
    echo
    echo "API health:"
    curl -fsS http://127.0.0.1:${API_PORT:-8000}/health || true
    echo
    echo "Web health:"
    curl -fsS http://127.0.0.1:${WEB_PORT:-80}/health || true
    echo
    ;;
  shell-api)
    require_env
    compose exec api /bin/sh
    ;;
  shell-db)
    require_env
    compose exec postgres psql -U "${POSTGRES_USER:-ems}" -d "${POSTGRES_DB:-ems}"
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
  help|--help|-h)
    usage
    ;;
  *)
    echo "Unknown command: ${cmd}" >&2
    usage
    exit 1
    ;;
esac
