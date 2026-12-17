#!/usr/bin/env sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$ROOT_DIR"

DEV_MODE=0
USE_TUNNEL=0
USE_MINIO=0
NO_BROWSER=0

for arg in "$@"; do
  case "$arg" in
    --dev) DEV_MODE=1 ;;
    --tunnel) USE_TUNNEL=1 ;;
    --minio) USE_MINIO=1 ;;
    --no-browser) NO_BROWSER=1 ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: $0 [--dev] [--tunnel] [--minio] [--no-browser]" >&2
      exit 2
      ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required. Install Docker and try again." >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 is required ('docker compose')." >&2
  exit 1
fi

generate_hex() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 16
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import secrets; print(secrets.token_hex(16))"
  else
    echo "openssl or python3 is required to generate random credentials." >&2
    exit 1
  fi
}

generate_fernet_key() {
  if command -v python3 >/dev/null 2>&1; then
    python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
  elif command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n'
    printf '\n'
  else
    echo "python3 or openssl is required to generate TOKEN_ENCRYPTION_KEY." >&2
    exit 1
  fi
}

if [ ! -f ".env" ]; then
  if [ ! -f ".env.example" ]; then
    echo "Missing .env.example in $ROOT_DIR" >&2
    exit 1
  fi

  DB_PASS="$(generate_hex)"
  FERNET_KEY="$(generate_fernet_key)"
  cp ".env.example" ".env"

  if command -v python3 >/dev/null 2>&1; then
    POSTQUEUE_DB_PASS="$DB_PASS" POSTQUEUE_FERNET_KEY="$FERNET_KEY" POSTQUEUE_DEV="$DEV_MODE" \
      python3 -c '
import os
from pathlib import Path
env_path = Path(".env")
text = env_path.read_text(encoding="utf-8")
db_pass = os.environ["POSTQUEUE_DB_PASS"]
fernet = os.environ["POSTQUEUE_FERNET_KEY"]
text = text.replace("POSTGRES_PASSWORD=change_me_postgres_password", f"POSTGRES_PASSWORD={db_pass}")
text = text.replace("postgresql://postqueue:change_me_postgres_password@", f"postgresql://postqueue:{db_pass}@")
text = text.replace("TOKEN_ENCRYPTION_KEY=change_me_generate_fernet_key", f"TOKEN_ENCRYPTION_KEY={fernet}")
if os.environ.get("POSTQUEUE_DEV") != "1":
    text = text.replace("\nSTORAGE_BACKEND=s3\n", "\nSTORAGE_BACKEND=local\n")
env_path.write_text(text, encoding="utf-8")
'
  else
    sed -i.bak \
      -e "s|POSTGRES_PASSWORD=change_me_postgres_password|POSTGRES_PASSWORD=${DB_PASS}|g" \
      -e "s|postgresql://postqueue:change_me_postgres_password@|postgresql://postqueue:${DB_PASS}@|g" \
      -e "s|TOKEN_ENCRYPTION_KEY=change_me_generate_fernet_key|TOKEN_ENCRYPTION_KEY=${FERNET_KEY}|g" \
      ".env"
    if [ "$DEV_MODE" -eq 0 ]; then
      sed -i.bak -e "s|^STORAGE_BACKEND=s3$|STORAGE_BACKEND=local|" ".env"
    fi
    rm -f ".env.bak"
  fi
  echo "Created .env from .env.example with generated local credentials."
fi

COMPOSE_FILE="docker-compose.release.yml"
if [ "$DEV_MODE" -eq 1 ] || [ ! -f "$COMPOSE_FILE" ]; then
  COMPOSE_FILE="docker-compose.yml"
fi

set -- compose -f "$COMPOSE_FILE"
if [ "$USE_MINIO" -eq 1 ]; then
  set -- "$@" --profile minio
fi
if [ "$USE_TUNNEL" -eq 1 ]; then
  set -- "$@" --profile tunnel
fi
set -- "$@" up -d
if [ "$DEV_MODE" -eq 1 ]; then
  set -- "$@" --build
fi

echo "Starting Postqueue via $COMPOSE_FILE..."
docker "$@"

READY=0
i=0
while [ "$i" -lt 30 ]; do
  if command -v curl >/dev/null 2>&1; then
    if curl -fsS http://localhost:8000/health >/dev/null 2>&1; then
      READY=1
      break
    fi
  elif command -v python3 >/dev/null 2>&1; then
    if python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=2)" >/dev/null 2>&1; then
      READY=1
      break
    fi
  fi
  sleep 1
  i=$((i + 1))
done

echo "Postqueue is available at http://localhost:8000"
if [ "$USE_TUNNEL" -eq 1 ]; then
  echo "Check Cloudflare Tunnel URL with: docker compose -f $COMPOSE_FILE logs cloudflared"
fi

if [ "$READY" -eq 1 ] && [ "$NO_BROWSER" -eq 0 ]; then
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open http://localhost:8000 >/dev/null 2>&1 || true
  elif command -v open >/dev/null 2>&1; then
    open http://localhost:8000 >/dev/null 2>&1 || true
  fi
fi
