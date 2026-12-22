#!/usr/bin/env python3
"""Lightweight REST API wrapper around Google Assistant SDK textinput."""

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import re
import threading
import time
from urllib.parse import parse_qs, urlparse
import uuid

import google.auth.transport.grpc
import google.auth.transport.requests
import google.oauth2.credentials
from googlesamples.assistant.grpc.textinput import (
    DEFAULT_GRPC_DEADLINE,
    SampleTextAssistant,
)

API_ENDPOINT = "embeddedassistant.googleapis.com"
DEFAULT_CREDENTIALS_PATH = "/root/.config/google-oauthlib-tool/credentials.json"
MAX_COMPLETED_JOBS = 100
MAX_DELAY_SECONDS = 30 * 86400  # 30 days

_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_DURATION_PART_RE = re.compile(r"(\d+)([dhms])", re.IGNORECASE)
_DURATION_FULL_RE = re.compile(r"(?:\d+[dhms])+", re.IGNORECASE)

logger = logging.getLogger("gassistant-api")


def _iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_delay(value: str) -> float:
    """Parse duration strings like '10s', '1m', '1h', '1d', '1m10s' into seconds."""
    cleaned = re.sub(r"\s+", "", value.strip())
    if not cleaned:
        raise ValueError("delay cannot be empty")

    if cleaned.isdigit():
        total = float(cleaned)
    elif _DURATION_FULL_RE.fullmatch(cleaned):
        total = sum(
            int(amount) * _UNIT_SECONDS[unit.lower()]
            for amount, unit in _DURATION_PART_RE.findall(cleaned)
        )
    else:
        raise ValueError(
            f"invalid delay '{value}'. Use formats like '10s', '1m', '1h', '1d', or '1m10s'."
        )

    if total <= 0:
        raise ValueError("delay must be greater than 0")
    if total > MAX_DELAY_SECONDS:
        raise ValueError(f"delay cannot exceed {MAX_DELAY_SECONDS} seconds (30d)")
    return float(total)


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


class JobManager:
    """In-memory scheduler for delayed Assistant commands."""

    def __init__(self, client: AssistantClient):
        self._client = client
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._timers: dict[str, threading.Timer] = {}

    def _serialize(self, job: dict) -> dict:
        data = {
            "job_id": job["job_id"],
            "status": job["status"],
            "device_id": job["device_id"],
            "model_id": job["model_id"],
            "lang": job["lang"],
            "query": job["query"],
            "delay": job["delay"],
            "delay_seconds": job["delay_seconds"],
            "created_at": _iso_utc(job["created_ts"]),
            "scheduled_for": _iso_utc(job["run_ts"]),
            "started_at": _iso_utc(job["started_ts"]) if job["started_ts"] else None,
            "completed_at": _iso_utc(job["completed_ts"]) if job["completed_ts"] else None,
            "response_text": job["response_text"],
            "error": job["error"],
            "status_url": f"/jobs/{job['job_id']}",
        }
        if job["status"] == "scheduled":
            data["remaining_seconds"] = max(0.0, round(job["run_ts"] - time.time(), 1))
        else:
            data["remaining_seconds"] = 0.0
        return data

    def _prune_locked(self):
        finished = [
            (job_id, job["completed_ts"] or job["created_ts"])
            for job_id, job in self._jobs.items()
            if job["status"] in ("completed", "failed", "cancelled")
        ]
        if len(finished) <= MAX_COMPLETED_JOBS:
            return
        finished.sort(key=lambda item: item[1])
        for job_id, _ in finished[: len(finished) - MAX_COMPLETED_JOBS]:
            self._jobs.pop(job_id, None)

    def schedule(
        self,
        device_id: str,
        model_id: str,
        lang: str,
        query: str,
        delay: str,
        delay_seconds: float,
    ) -> dict:
        now = time.time()
        job_id = uuid.uuid4().hex[:12]
        job = {
            "job_id": job_id,
            "status": "scheduled",
            "device_id": device_id,
            "model_id": model_id,
            "lang": lang,
            "query": query,
            "delay": delay,
            "delay_seconds": delay_seconds,
            "created_ts": now,
            "run_ts": now + delay_seconds,
            "started_ts": None,
            "completed_ts": None,
            "response_text": None,
            "error": None,
        }
        timer = threading.Timer(delay_seconds, self._execute, args=(job_id,))
        timer.daemon = True

        with self._lock:
            self._jobs[job_id] = job
            self._timers[job_id] = timer
            serialized = self._serialize(job)

        timer.start()
        logger.info("Scheduled job %s in %s (%.0fs): %s", job_id, delay, delay_seconds, query)
        return serialized

    def _execute(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            self._timers.pop(job_id, None)
            if not job or job["status"] != "scheduled":
                return
            job["status"] = "running"
            job["started_ts"] = time.time()
            device_id = job["device_id"]
            model_id = job["model_id"]
            query = job["query"]
            lang = job["lang"]

        logger.info("Executing job %s on %s: %s", job_id, device_id, query)
        try:
            response_text, _ = self._client.ask(
                device_id=device_id,
                model_id=model_id,
                text=query,
                lang=lang,
            )
            with self._lock:
                job["status"] = "completed"
                job["response_text"] = response_text or ""
                job["completed_ts"] = time.time()
                self._prune_locked()
            logger.info("Job %s completed", job_id)
        except Exception as exc:
            logger.exception("Job %s failed", job_id)
            with self._lock:
                job["status"] = "failed"
                job["error"] = str(exc)
                job["completed_ts"] = time.time()
                self._prune_locked()

    def get(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            return self._serialize(job) if job else None

    def list(self, status_filter: str | None = None) -> list[dict]:
        with self._lock:
            jobs = list(self._jobs.values())
            if status_filter:
                jobs = [j for j in jobs if j["status"] == status_filter]
            jobs.sort(key=lambda j: j["run_ts"])
            return [self._serialize(j) for j in jobs]

    def count_scheduled(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j["status"] == "scheduled")

    def cancel(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None, "not_found"
            if job["status"] != "scheduled":
                return self._serialize(job), "conflict"
            timer = self._timers.pop(job_id, None)
            if timer:
                timer.cancel()
            job["status"] = "cancelled"
            job["completed_ts"] = time.time()
            self._prune_locked()
            serialized = self._serialize(job)

        logger.info("Cancelled job %s", job_id)
        return serialized, "cancelled"


def make_handler(
    client: AssistantClient,
    jobs: JobManager,
    default_model_id: str,
    default_lang: str,
    api_key: str,
):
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
                        "scheduled_jobs": jobs.count_scheduled(),
                    },
                )
                return

            if not self._check_auth():
                return

            if parsed.path == "/jobs":
                query_params = parse_qs(parsed.query)
                status_filter = (query_params.get("status") or [None])[0]
                result = jobs.list(status_filter=status_filter)
                self._send_json(200, {"count": len(result), "jobs": result})
                return

            if parsed.path.startswith("/jobs/"):
                job_id = parsed.path[len("/jobs/") :].strip("/")
                if not job_id or "/" in job_id:
                    self._send_json(404, {"error": "not found"})
                    return
                job = jobs.get(job_id)
                if not job:
                    self._send_json(404, {"error": f"job '{job_id}' not found"})
                    return
                self._send_json(200, job)
                return

            self._send_json(404, {"error": "not found"})

        def do_DELETE(self):
            if not self._check_auth():
                return

            parsed = urlparse(self.path)
            if parsed.path.startswith("/jobs/"):
                job_id = parsed.path[len("/jobs/") :].strip("/")
                if not job_id or "/" in job_id:
                    self._send_json(404, {"error": "not found"})
                    return
                job, outcome = jobs.cancel(job_id)
                if outcome == "not_found":
                    self._send_json(404, {"error": f"job '{job_id}' not found"})
                    return
                if outcome == "conflict":
                    self._send_json(
                        409,
                        {"error": f"job '{job_id}' cannot be cancelled (status: {job['status']})"},
                    )
                    return
                self._send_json(200, {"message": "Job cancelled", "job": job})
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
            delay = (query_params.get("delay") or [None])[0]
            if delay is None:
                delay = body.get("delay")

            if not device_id or not isinstance(device_id, str):
                self._send_json(400, {"error": "device_id is required (query param or JSON field)"})
                return
            if not text or not isinstance(text, str):
                self._send_json(400, {"error": "text is required in JSON body"})
                return

            if delay is not None:
                try:
                    delay_str = str(delay).strip()
                    delay_seconds = parse_delay(delay_str)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return

                job = jobs.schedule(
                    device_id=device_id.strip(),
                    model_id=model_id.strip(),
                    lang=lang.strip(),
                    query=text.strip(),
                    delay=delay_str,
                    delay_seconds=delay_seconds,
                )
                self._send_json(
                    202,
                    {
                        "message": f"Command scheduled to run in {delay_str}",
                        **job,
                    },
                )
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
    jobs = JobManager(client)
    handler = make_handler(client, jobs, default_model_id, default_lang, api_key)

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
