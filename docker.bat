@echo off
setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
set "ENV_FILE=%SCRIPT_DIR%.env.docker"
set "COMPOSE_FILE=%SCRIPT_DIR%docker-compose.yml"

if "%1"=="" goto help
if "%1"=="help" goto help
if "%1"=="-h" goto help
if "%1"=="--help" goto help

if not exist "%ENV_FILE%" (
  echo Missing %ENV_FILE%
  echo Copy .env.docker.example to .env.docker and update POSTGRES_PASSWORD/DATABASE_URL.
  exit /b 1
)

set "CMD=%1"
shift

if "%CMD%"=="up" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" up -d --build
  if errorlevel 1 exit /b !errorlevel!
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" ps
  exit /b !errorlevel!
)

if "%CMD%"=="down" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" down
  exit /b !errorlevel!
)

if "%CMD%"=="restart" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" restart %*
  exit /b !errorlevel!
)

if "%CMD%"=="build" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" build %*
  exit /b !errorlevel!
)

if "%CMD%"=="rebuild" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" build --no-cache %*
  exit /b !errorlevel!
)

if "%CMD%"=="ps" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" ps
  exit /b !errorlevel!
)

if "%CMD%"=="logs" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" logs -f %*
  exit /b !errorlevel!
)

if "%CMD%"=="health" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" ps
  powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/health -TimeoutSec 8).Content } catch { $_.Exception.Message }"
  powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1/health -TimeoutSec 8).Content } catch { $_.Exception.Message }"
  exit /b 0
)

if "%CMD%"=="shell-api" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" exec api /bin/sh
  exit /b !errorlevel!
)

if "%CMD%"=="shell-db" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" exec postgres psql -U ems -d ems
  exit /b !errorlevel!
)

if "%CMD%"=="exec" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" exec %*
  exit /b !errorlevel!
)

if "%CMD%"=="config" (
  docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" config
  exit /b !errorlevel!
)

if "%CMD%"=="clean" (
  set /p confirm="This removes containers, named volumes, and built images. Continue? (y/N): "
  if /i "!confirm!"=="y" docker compose -f "%COMPOSE_FILE%" --env-file "%ENV_FILE%" down -v --rmi local
  exit /b !errorlevel!
)

echo Unknown command: %CMD%
goto help

:help
echo Docker helper
echo.
echo Usage: docker.bat ^<command^> [args]
echo.
echo Commands:
echo   up                 Build and start all services in the background
echo   down               Stop services, keep named volumes
echo   restart            Restart services
echo   build              Build images
echo   rebuild            Build images without cache
echo   ps                 Show service status
echo   logs [service]     Follow logs for all services or one service
echo   health             Show service status and probe API/Web URLs
echo   shell-api          Open a shell in the API container
echo   shell-db           Open psql in the Postgres container
echo   exec ^<svc^> ^<cmd^> Execute a command in a service container
echo   clean              Stop services and remove named volumes/images
echo   config             Render the merged Compose config
exit /b 0
