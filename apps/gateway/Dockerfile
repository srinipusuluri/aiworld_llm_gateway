# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    ENVIRONMENT=production

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY gateway ./gateway
COPY pyproject.toml ./

RUN useradd --system --create-home --uid 10001 gateway \
    && mkdir -p /data && chown gateway /data
USER gateway

# Default to a sqlite file on a volume; override DATABASE_URL for Postgres.
ENV DATABASE_URL=sqlite+aiosqlite:////data/gateway.db

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'), timeout=2)"

# SIGTERM -> /ready answers 503 (draining), in-flight requests get up to GRACEFUL_SHUTDOWN_S.
ENV GRACEFUL_SHUTDOWN_S=25
CMD ["sh", "-c", "exec uvicorn gateway.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --timeout-graceful-shutdown ${GRACEFUL_SHUTDOWN_S}"]
