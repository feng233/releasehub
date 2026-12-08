# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm

ARG APP_VERSION=1.3.0

LABEL org.opencontainers.image.title="ReleaseHub" \
      org.opencontainers.image.description="GitHub Release monitor with a web UI, auto download, archives and version history" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    PORT=8080 \
    APP_VERSION=${APP_VERSION}

WORKDIR /app

# The Python base image already ships CA certificates; no apt-get required.
COPY releasehub ./releasehub
COPY web ./web
COPY run.py ./run.py
COPY entrypoint.py /entrypoint.py

RUN mkdir -p /data \
    && chmod 0755 /entrypoint.py

EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=6s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os; import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:' + (os.getenv('PORT') or '8080') + '/healthz').read()"]

STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "/entrypoint.py"]
CMD ["python", "-m", "releasehub"]
