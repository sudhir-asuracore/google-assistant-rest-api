# Google Assistant REST API (Docker)

A lightweight, zero-extra-dependency Dockerized REST API wrapper around the Google Assistant SDK (`textinput`) that lets you send text commands to Google Assistant over HTTP on your local network.

## Features

- **Working Python 3.10+ Docker image** — pins compatible versions of `google-assistant-sdk==0.6.0`, `google-assistant-grpc==0.2.1`, `urllib3<2`, and `protobuf<4` (works around upstream `futures` backtracking and Python 3.10 `collections.Mapping` issues).
- **Simple HTTP REST API** — built with Python stdlib `ThreadingHTTPServer` (no Flask/click dependency conflicts).
- **Single CLI helper script** — [`assistant.sh`](assistant.sh) handles building, OAuth authentication, device registration, CLI queries, and container lifecycle.
- **Portable `.env` configuration** — supports relative paths (`./creds`) and `~/` expansion for easy deployment to another machine on your LAN.
- **Optional API key auth** — protect `POST /ask` with an `X-API-Key` header if desired.

## Prerequisites

- Docker
- Bash & `curl`
- A Google Cloud project with the **Google Assistant API** enabled and an OAuth 2.0 `client_secret.json` downloaded.

> **Note:** The Google Assistant SDK is deprecated upstream, and Google has restricted the OAuth out-of-band (`--headless`) flow for some newer OAuth clients.

## Quick Start

1. **Clone and configure**
   ```bash
   git clone https://github.com/sudhir-asuracore/google-assistant-rest-api.git
   cd google-assistant-rest-api
   cp .env.example .env
   ```
   Edit `.env` and set `CREDS_DIR` and `CLIENT_SECRET` (relative paths like `./gassistant-creds` or `~/gassistant-creds` both work).

2. **Build the Docker image**
   ```bash
   ./assistant.sh build
   ```

3. **Authenticate (first time only)**
   Place your downloaded `client_secret.json` at the path configured by `CLIENT_SECRET`, then run:
   ```bash
   ./assistant.sh auth
   ```
   This saves `credentials.json` inside `CREDS_DIR`.

4. **Register a device model and instance (first time only)**
   `project_id` is read automatically from `CLIENT_SECRET` (or set `PROJECT_ID` to override).
   ```bash
   ./assistant.sh register-model
   ./assistant.sh register-device
   ```

5. **Start the REST API**
   ```bash
   ./assistant.sh serve
   ```
   The API listens on `http://localhost:8080` (configurable via `API_PORT` in `.env`).

---

## REST API

### `GET /health`

Checks whether the server is running and `credentials.json` is mounted.

```bash
curl -s http://localhost:8080/health
```

Response (`200 OK`):
```json
{
  "status": "ok",
  "credentials_path": "/root/.config/google-oauthlib-tool/credentials.json"
}
```

If `credentials.json` is missing, `status` is `"missing_credentials"`.

### `POST /ask`

Sends a text command to Google Assistant.

- **Query parameters**
  - `device_id` *(required, or pass in JSON body)*: Registered device ID.
  - `model_id` *(optional)*: Overrides `MODEL_ID` from `.env`.
  - `lang` *(optional)*: Overrides `ASSISTANT_LANG` from `.env` (default `en-US`).
- **Headers**
  - `Content-Type: application/json`
  - `X-API-Key: <key>` *(only required if `API_KEY` is set in `.env`)*
- **JSON body**
  - `text` *(required)*: Text command to send to Assistant.
  - `device_id` *(optional if passed as query param)*
  - `model_id` *(optional)*
  - `lang` *(optional)*

#### Examples

```bash
# device_id as query parameter
curl -s -X POST "http://localhost:8080/ask?device_id=linux-cli-assistant-v1" \
  -H "Content-Type: application/json" \
  -d '{"text": "turn off all lights"}'

# With optional X-API-Key header
curl -s -X POST "http://localhost:8080/ask?device_id=linux-cli-assistant-v1" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-secret-key" \
  -d '{"text": "what time is it"}'

# device_id in JSON body instead of query parameter
curl -s -X POST "http://localhost:8080/ask" \
  -H "Content-Type: application/json" \
  -d '{"device_id": "linux-cli-assistant-v1", "text": "what is the weather"}'
```

#### Responses

Success (`200 OK`):
```json
{
  "device_id": "linux-cli-assistant-v1",
  "model_id": "linux-cli-assistant-v1",
  "query": "what time is it",
  "response_text": "It's 10:45 PM."
}
```

> Note: Some Assistant actions execute without returning display text, in which case `response_text` is `""`.

Errors:
- `400 Bad Request` — invalid JSON, missing `device_id`, or missing `text`.
- `401 Unauthorized` — `API_KEY` is configured and `X-API-Key` header is missing or invalid.
- `404 Not Found` — unknown route.
- `500 Internal Server Error` — missing credentials file or Assistant API/gRPC error.

---

## Configuration (`.env`)

`assistant.sh` automatically loads `.env` from the repository directory (explicit environment variables always override `.env`). See [`.env.example`](.env.example) for a template.

| Variable | Default | Description |
| --- | --- | --- |
| `IMAGE_NAME` | `gassistant-cli:latest` | Docker image tag |
| `CONTAINER_NAME` | `gassistant-api` | Container name used by `serve`/`stop`/`logs`/`status` |
| `CREDS_DIR` | `./creds` | Host directory containing `credentials.json` (supports `~/` and relative paths) |
| `CLIENT_SECRET` | `$CREDS_DIR/client_secret.json` | Path to Google Cloud OAuth `client_secret.json` |
| `PROJECT_ID` | *(auto-read from `CLIENT_SECRET`)* | Google Cloud project ID |
| `MODEL_ID` | `linux-cli-assistant-v1` | Default device model ID |
| `DEVICE_ID` | *(empty)* | Default device ID for CLI `ask` / `register-device` |
| `ASSISTANT_LANG` | `en-US` | Default language code |
| `API_HOST` | `0.0.0.0` | Bind address inside container |
| `API_PORT` | `8080` | Host port exposed by `serve` |
| `API_KEY` | *(empty / disabled)* | Optional secret required in `X-API-Key` header |
| `LOG_LEVEL` | `INFO` | Python logging level |

---

## `assistant.sh` Commands

| Command | Description |
| --- | --- |
| `build` | Build the Docker image |
| `auth` | Run OAuth flow and save `credentials.json` to `CREDS_DIR` |
| `serve` | Start the REST API container in detached mode (`--restart unless-stopped`) |
| `stop` | Stop and remove the REST API container |
| `status` | Show container status and query `GET /health` |
| `logs` | Follow container logs |
| `register-model` | Register a device model |
| `register-device` | Register a device instance under the model |
| `list-models` | List registered device models |
| `list-devices` | List registered devices |
| `ask [text...]` | Send a one-shot text command via CLI (reads stdin if omitted) |
| `shell` | Open an interactive bash shell inside the container |

---

## Deploying to Another Machine

1. **Export the image**
   ```bash
   docker save gassistant-cli:latest | gzip > gassistant-cli.tar.gz
   ```
2. **Copy** `gassistant-cli.tar.gz`, `assistant.sh`, `.env`, and your `CREDS_DIR` (containing `credentials.json`) to the target host.
3. **Load and start** on the target host:
   ```bash
   docker load -i gassistant-cli.tar.gz
   ./assistant.sh serve
   ```
4. **Call it over your LAN**:
   ```bash
   curl -s -X POST "http://<TARGET_IP>:8080/ask?device_id=linux-cli-assistant-v1" \
     -H "Content-Type: application/json" \
     -d '{"text": "turn off all lights"}'
   ```

## Security Notes

- Never commit `.env`, `client_secret.json`, or `credentials.json` (all ignored by `.gitignore` and `.dockerignore`).
- This server is intended for **trusted local networks**. If exposing it more broadly, set `API_KEY` and place it behind a reverse proxy with TLS.

## License

This project is licensed under the [MIT License](LICENSE).
