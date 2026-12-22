FROM python:3.10-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# System libraries required for sounddevice, cffi, and TLS/gRPC builds
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libasound2-dev \
    libffi-dev \
    libssl-dev \
    portaudio19-dev \
    && rm -rf /var/lib/apt/lists/*

# Install google-assistant-sdk 0.6.0 with --no-deps because its [samples] extra
# unconditionally requires Python 2-only `futures`, causing pip to backtrack to 0.3.3.
# Pin urllib3 < 2 (>= 1.26.20 for Python 3.10 compatibility) and protobuf < 4.
RUN pip install \
    "google-assistant-grpc==0.2.1" \
    "google-auth-oauthlib[tool]>=0.2.0,<0.3" \
    "urllib3[secure]>=1.26.20,<2" \
    "protobuf>=3.20.3,<4" \
    "sounddevice>=0.3.7,<0.4" \
    "click>=6.7,<7" \
    "tenacity>=4.1.0,<5" \
    && pip install --no-deps "google-assistant-sdk==0.6.0"

WORKDIR /app

COPY api_server.py /app/api_server.py

ENV API_HOST=0.0.0.0 \
    API_PORT=8080 \
    CREDENTIALS_PATH=/root/.config/google-oauthlib-tool/credentials.json

EXPOSE 8080

CMD ["python", "/app/api_server.py"]
