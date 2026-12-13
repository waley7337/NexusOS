FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as an unprivileged user. The app writes nothing to disk, so the code
# stays root-owned and read-only for the runtime user.
RUN useradd --system --uid 10001 --no-create-home app
USER app

# Render (10000 by default) and most PaaS inject PORT at runtime; 8000 is the
# local default.
ENV PORT=8000
EXPOSE 8000

# Liveness only (no database dependency), so a database blip does not mark
# the API unhealthy (and, on a scale-to-zero database such as Neon, so health
# probes never wake the database). Readiness is /api/v1/ready. Render's
# health checks are configured by healthCheckPath in render.yaml; Render's
# docs do not mention Docker HEALTHCHECK, so this one is for docker/compose.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/api/v1/health' % os.environ.get('PORT','8000'), timeout=2).status == 200 else 1)"

# bin/start: optional migrate + seed (MIGRATE_ON_START), then exec uvicorn
# with one worker on ${PORT}. exec keeps uvicorn as PID 1 for SIGTERM.
CMD ["/app/bin/start"]
