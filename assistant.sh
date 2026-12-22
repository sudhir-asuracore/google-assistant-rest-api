#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env}"

# Load .env if present, preserving any environment variables explicitly passed
if [[ -f "$ENV_FILE" ]]; then
  while IFS='=' read -r key value; do
    # Skip empty lines and comments
    [[ -z "$key" || "$key" =~ ^[[:space:]]*# ]] && continue
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    # Strip optional surrounding quotes
    value="${value#\"}"
    value="${value%\"}"
    value="${value#\'}"
    value="${value%\'}"
    if [[ -z "${!key+x}" ]]; then
      export "$key=$value"
    fi
  done < "$ENV_FILE"
fi

# Expand leading ~ and resolve relative paths against SCRIPT_DIR
expand_path() {
  local p="$1"
  if [[ "$p" == "~" ]]; then
    p="$HOME"
  elif [[ "$p" == "~/"* ]]; then
    p="$HOME/${p#"~/"}"
  elif [[ "$p" != /* ]]; then
    p="$SCRIPT_DIR/$p"
  fi
  printf '%s' "$p"
}

# Configurable via .env or environment variables
IMAGE_NAME="${IMAGE_NAME:-gassistant-cli:latest}"
CONTAINER_NAME="${CONTAINER_NAME:-gassistant-api}"
CREDS_DIR="$(expand_path "${CREDS_DIR:-./creds}")"
if [[ -z "${CLIENT_SECRET:-}" ]]; then
  if [[ -f "$CREDS_DIR/client_secret.json" ]]; then
    CLIENT_SECRET="$CREDS_DIR/client_secret.json"
  elif [[ -f "/creds/client_secret.json" ]]; then
    CLIENT_SECRET="/creds/client_secret.json"
  else
    CLIENT_SECRET="$CREDS_DIR/client_secret.json"
  fi
else
  CLIENT_SECRET="$(expand_path "$CLIENT_SECRET")"
fi
PROJECT_ID="${PROJECT_ID:-}"
MODEL_ID="${MODEL_ID:-linux-cli-assistant-v1}"
DEVICE_ID="${DEVICE_ID:-}"
ASSISTANT_LANG="${ASSISTANT_LANG:-en-US}"
MANUFACTURER="${MANUFACTURER:-Personal}"
PRODUCT_NAME="${PRODUCT_NAME:-Linux CLI Assistant}"
DEVICE_TYPE="${DEVICE_TYPE:-SWITCH}"
API_HOST="${API_HOST:-0.0.0.0}"
API_PORT="${API_PORT:-8080}"
API_KEY="${API_KEY:-}"
LOG_LEVEL="${LOG_LEVEL:-INFO}"
SCOPE="https://www.googleapis.com/auth/assistant-sdk-prototype"

# Docker credential mount path for google-oauthlib-tool
CONTAINER_CREDS_DIR="/root/.config/google-oauthlib-tool"

usage() {
  cat <<EOF
Usage: $(basename "$0") <command> [args...]

Commands:
  build                 Build the Docker image ($IMAGE_NAME)
  auth                  Run OAuth2 flow and save credentials to $CREDS_DIR
  serve                 Start the REST API container ($CONTAINER_NAME) on port $API_PORT
  stop                  Stop and remove the REST API container ($CONTAINER_NAME)
  status                Show REST API container status and /health response
  logs                  Follow REST API container logs
  register-model        Register a device model with the Assistant API
  register-device       Register a device instance under the model
  list-models           List registered device models
  list-devices          List registered devices
  ask [text...]         Send a text command (or read from stdin if omitted)
  shell                 Open an interactive bash shell inside the container
  help                  Show this help message

Configuration (loaded from $ENV_FILE if present; env vars override):
  IMAGE_NAME            Docker image tag (default: $IMAGE_NAME)
  CONTAINER_NAME        Container name for serve/stop/logs (default: $CONTAINER_NAME)
  CREDS_DIR             Host credentials directory (default: $CREDS_DIR)
  CLIENT_SECRET         Path to client_secret.json (default: $CLIENT_SECRET)
  PROJECT_ID            Google Cloud project ID (auto-read from CLIENT_SECRET if unset)
  MODEL_ID              Device model ID (default: $MODEL_ID)
  DEVICE_ID             Device instance ID (required for register-device / ask)
  ASSISTANT_LANG        Language code (default: $ASSISTANT_LANG)
  API_PORT              Host port for REST API (default: $API_PORT)
  API_KEY               Optional X-API-Key secret for POST /ask

Examples:
  $(basename "$0") build
  $(basename "$0") auth
  $(basename "$0") serve
  curl -s -X POST "http://localhost:$API_PORT/ask?device_id=linux-cli-assistant-v1" \\
    -H "Content-Type: application/json" \\
    -d '{"text": "what time is it"}'
  $(basename "$0") ask "turn off all lights"
EOF
}

require_var() {
  local name="$1"
  local value="${!name:-}"
  if [[ -z "$value" ]]; then
    echo "Error: $name must be set." >&2
    exit 1
  fi
}

resolve_project_id() {
  if [[ -n "$PROJECT_ID" ]]; then
    return 0
  fi

  if [[ -f "$CLIENT_SECRET" ]]; then
    PROJECT_ID="$(python3 -c '
import json, sys
with open(sys.argv[1], "r", encoding="utf-8") as f:
    data = json.load(f)
section = data.get("installed") or data.get("web") or {}
print(section.get("project_id", ""))
' "$CLIENT_SECRET")"
  fi

  if [[ -z "$PROJECT_ID" ]]; then
    echo "Error: PROJECT_ID is not set and could not be read from $CLIENT_SECRET." >&2
    exit 1
  fi
}

ensure_creds_dir() {
  mkdir -p "$CREDS_DIR"
}

run_docker() {
  ensure_creds_dir
  docker run --rm \
    -v "$CREDS_DIR:$CONTAINER_CREDS_DIR" \
    "$@"
}

cmd_build() {
  docker build -t "$IMAGE_NAME" "$SCRIPT_DIR"
}

cmd_serve() {
  ensure_creds_dir
  if [[ ! -f "$CREDS_DIR/credentials.json" ]]; then
    echo "Warning: $CREDS_DIR/credentials.json not found. Run './$(basename "$0") auth' first." >&2
  fi

  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  docker run -d \
    --name "$CONTAINER_NAME" \
    --restart unless-stopped \
    -p "${API_PORT}:8080" \
    -v "$CREDS_DIR:$CONTAINER_CREDS_DIR:ro" \
    -e "API_HOST=$API_HOST" \
    -e "API_PORT=8080" \
    -e "MODEL_ID=$MODEL_ID" \
    -e "ASSISTANT_LANG=$ASSISTANT_LANG" \
    -e "API_KEY=$API_KEY" \
    -e "LOG_LEVEL=$LOG_LEVEL" \
    "$IMAGE_NAME" >/dev/null

  echo "Started $CONTAINER_NAME on http://localhost:${API_PORT}"
}

cmd_stop() {
  docker rm -f "$CONTAINER_NAME"
}

cmd_status() {
  docker ps -a --filter "name=^${CONTAINER_NAME}$" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
  echo "---"
  curl -fsS "http://localhost:${API_PORT}/health" && echo || echo "Health check unreachable on port ${API_PORT}"
}

cmd_logs() {
  docker logs -f "$CONTAINER_NAME"
}

cmd_auth() {
  ensure_creds_dir
  if [[ ! -f "$CLIENT_SECRET" ]]; then
    echo "Error: client secret file not found: $CLIENT_SECRET" >&2
    echo "Download it from Google Cloud Console and place it there, or set CLIENT_SECRET." >&2
    exit 1
  fi

  local secret_dir secret_name
  secret_dir="$(cd "$(dirname "$CLIENT_SECRET")" && pwd)"
  secret_name="$(basename "$CLIENT_SECRET")"

  docker run -it --rm \
    -v "$CREDS_DIR:$CONTAINER_CREDS_DIR" \
    -v "$secret_dir:/creds:ro" \
    "$IMAGE_NAME" \
    google-oauthlib-tool \
      --client-secrets "/creds/$secret_name" \
      --scope "$SCOPE" \
      --save \
      --headless
}

cmd_register_model() {
  resolve_project_id
  run_docker "$IMAGE_NAME" \
    googlesamples-assistant-devicetool \
      --project-id "$PROJECT_ID" \
      register-model \
      --manufacturer "$MANUFACTURER" \
      --product-name "$PRODUCT_NAME" \
      --type "$DEVICE_TYPE" \
      --model "$MODEL_ID"
}

cmd_register_device() {
  resolve_project_id
  require_var DEVICE_ID
  run_docker "$IMAGE_NAME" \
    googlesamples-assistant-devicetool \
      --project-id "$PROJECT_ID" \
      register-device \
      --device "$DEVICE_ID" \
      --model "$MODEL_ID" \
      --client-type SERVICE
}

cmd_list_models() {
  resolve_project_id
  run_docker "$IMAGE_NAME" \
    googlesamples-assistant-devicetool \
      --project-id "$PROJECT_ID" \
      list --model
}

cmd_list_devices() {
  resolve_project_id
  run_docker "$IMAGE_NAME" \
    googlesamples-assistant-devicetool \
      --project-id "$PROJECT_ID" \
      list --device
}

cmd_ask() {
  require_var DEVICE_ID
  require_var MODEL_ID

  local text_input=""
  if [[ $# -gt 0 ]]; then
    text_input="$*"
  else
    text_input="$(cat)"
  fi

  if [[ -z "$text_input" ]]; then
    echo "Error: no text command provided." >&2
    exit 1
  fi

  local lang="${ASSISTANT_LANG:-en-US}"
  local verbose="${VERBOSE:-0}"

  docker run --rm -i \
    -v "$CREDS_DIR:$CONTAINER_CREDS_DIR" \
    "$IMAGE_NAME" \
    python - "$DEVICE_ID" "$MODEL_ID" "$lang" "$verbose" "$text_input" <<'PYEOF'
import json
import logging
import sys

import google.auth.transport.grpc
import google.auth.transport.requests
import google.oauth2.credentials
from googlesamples.assistant.grpc.textinput import (
    DEFAULT_GRPC_DEADLINE,
    SampleTextAssistant,
)

device_id, model_id, lang, verbose, query = sys.argv[1:6]
logging.basicConfig(level=logging.DEBUG if verbose == "1" else logging.INFO)

creds_path = "/root/.config/google-oauthlib-tool/credentials.json"
with open(creds_path, "r", encoding="utf-8") as f:
    credentials = google.oauth2.credentials.Credentials(token=None, **json.load(f))

http_request = google.auth.transport.requests.Request()
credentials.refresh(http_request)

api_endpoint = "embeddedassistant.googleapis.com"
grpc_channel = google.auth.transport.grpc.secure_authorized_channel(
    credentials, http_request, api_endpoint
)
logging.info("Connecting to %s", api_endpoint)

with SampleTextAssistant(
    lang, model_id, device_id, False, grpc_channel, DEFAULT_GRPC_DEADLINE
) as assistant:
    print(f"<you> {query}")
    response_text, response_html = assistant.assist(text_query=query)
    if response_text:
        print(f"<@assistant> {response_text}")
    else:
        print("<@assistant> (no text response returned)")
        if verbose == "1" and response_html:
            print(response_html.decode("utf-8", errors="replace"))
PYEOF
}

cmd_shell() {
  ensure_creds_dir
  docker run -it --rm \
    -v "$CREDS_DIR:$CONTAINER_CREDS_DIR" \
    "$IMAGE_NAME" \
    /bin/bash
}

main() {
  local cmd="${1:-help}"
  shift || true

  case "$cmd" in
    build)           cmd_build "$@" ;;
    auth)            cmd_auth "$@" ;;
    serve)           cmd_serve "$@" ;;
    stop)            cmd_stop "$@" ;;
    status)          cmd_status "$@" ;;
    logs)            cmd_logs "$@" ;;
    register-model)  cmd_register_model "$@" ;;
    register-device) cmd_register_device "$@" ;;
    list-models)     cmd_list_models "$@" ;;
    list-devices)    cmd_list_devices "$@" ;;
    ask)             cmd_ask "$@" ;;
    shell)           cmd_shell "$@" ;;
    help|-h|--help)  usage ;;
    *)
      echo "Error: unknown command '$cmd'" >&2
      echo >&2
      usage >&2
      exit 1
      ;;
  esac
}

main "$@"
