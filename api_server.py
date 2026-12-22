#!/usr/bin/env python3
"""Lightweight REST API wrapper around Google Assistant SDK textinput."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import threading
from urllib.parse import parse_qs, urlparse

import google.auth.transport.grpc
import google.auth.transport.requests
import google.oauth2.credentials
from googlesamples.assistant.grpc.textinput import (
    DEFAULT_GRPC_DEADLINE,
    SampleTextAssistant,
)

API_ENDPOINT = "embeddedassistant.googleapis.com"
DEFAULT_CREDENTIALS_PATH = "/root/.config/google-oauthlib-tool/credentials.json"

logger = logging.getLogger("gassistant-api")


class AssistantClient:
    """Manages OAuth credentials and sends text queries over gRPC."""

    def __init__(self, credentials_path: str, grpc_deadline: int = DEFAULT_GRPC_DEADLINE):
        self.credentials_path = credentials_path
        self.grpc_deadline = grpc_deadline
        self._lock = threading.Lock()
        self._credentials = None
        self._http_request = google.auth.transport.requests.Request()
        self._grpc_channel = None

    def _ensure_channel(self):
        with self._lock:
            if self._credentials is None:
                with open(self.credentials_path, "r", encoding="utf-8") as f:
                    self._credentials = google.oauth2.credentials.Credentials(
                        token=None, **json.load(f)
                    )
            if not self._credentials.valid:
                self._credentials.refresh(self._http_request)
                self._grpc_channel = None
            if self._grpc_channel is None:
                self._grpc_channel = google.auth.transport.grpc.secure_authorized_channel(
                    self._credentials, self._http_request, API_ENDPOINT
                )
            return self._grpc_channel

    def ask(self, device_id: str, model_id: str, text: str, lang: str = "en-US"):
        channel = self._ensure_channel()
        with SampleTextAssistant(
            lang, model_id, device_id, False, channel, self.grpc_deadline
        ) as assistant:
            response_text, response_html = assistant.assist(text_query=text)
        return response_text, response_html


def make_handler(client: AssistantClient, default_model_id: str, default_lang: str, api_key: str):
    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self) -> bool:
            if not api_key:
                return True
            if self.headers.get("X-API-Key") == api_key:
                return True
            self._send_json(401, {"error": "unauthorized"})
            return False

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                creds_ok = os.path.isfile(client.credentials_path)
                self._send_json(
                    200,
                    {
                        "status": "ok" if creds_ok else "missing_credentials",
                        "credentials_path": client.credentials_path,
                    },
                )
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            if not self._check_auth():
                return

            parsed = urlparse(self.path)
            if parsed.path != "/ask":
                self._send_json(404, {"error": "not found"})
                return

            query_params = parse_qs(parsed.query)
            content_length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_length) if content_length > 0 else b""

            try:
                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "request body must be valid JSON"})
                return

            if not isinstance(body, dict):
                self._send_json(400, {"error": "JSON body must be an object"})
                return

            device_id = (query_params.get("device_id") or [None])[0] or body.get("device_id")
            text = body.get("text")
            model_id = (
                (query_params.get("model_id") or [None])[0]
                or body.get("model_id")
                or default_model_id
            )
            lang = (
                (query_params.get("lang") or [None])[0]
                or body.get("lang")
                or default_lang
            )

            if not device_id or not isinstance(device_id, str):
                self._send_json(400, {"error": "device_id is required (query param or JSON field)"})
                return
            if not text or not isinstance(text, str):
                self._send_json(400, {"error": "text is required in JSON body"})
                return

            try:
                response_text, _ = client.ask(
                    device_id=device_id.strip(),
                    model_id=model_id.strip(),
                    text=text.strip(),
                    lang=lang.strip(),
                )
            except FileNotFoundError:
                logger.error("Credentials file not found: %s", client.credentials_path)
                self._send_json(500, {"error": "credentials file not found"})
                return
            except Exception as exc:
                logger.exception("Assistant query failed")
                self._send_json(500, {"error": str(exc)})
                return

            self._send_json(
                200,
                {
                    "device_id": device_id,
                    "model_id": model_id,
                    "query": text,
                    "response_text": response_text or "",
                },
            )

        def log_message(self, format, *args):
            logger.info("%s - %s", self.client_address[0], format % args)

    return Handler


def main():
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    host = os.getenv("API_HOST", "0.0.0.0")
    port = int(os.getenv("API_PORT", "8080"))
    credentials_path = os.getenv("CREDENTIALS_PATH", DEFAULT_CREDENTIALS_PATH)
    default_model_id = os.getenv("MODEL_ID", "linux-cli-assistant-v1")
    default_lang = os.getenv("ASSISTANT_LANG", "en-US")
    api_key = os.getenv("API_KEY", "")

    client = AssistantClient(credentials_path=credentials_path)
    handler = make_handler(client, default_model_id, default_lang, api_key)

    server = ThreadingHTTPServer((host, port), handler)
    logger.info("Listening on http://%s:%d (credentials: %s)", host, port, credentials_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
