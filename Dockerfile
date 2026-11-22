# Piggyback API + web app.  docker compose --profile app up -d --build

# 1. Build the React app (outputs to api/static).
FROM node:22-slim AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# 2. Python runtime.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY simulator ./simulator
COPY detection ./detection
COPY recovery ./recovery
COPY db ./db
COPY api ./api
COPY benchmark ./benchmark
COPY results ./results
COPY --from=web /src/api/static ./api/static

RUN useradd --system --uid 10001 piggyback
USER piggyback

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=6 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f\"http://localhost:{os.environ.get('PORT', '8000')}/health\")"
# Request handling is CPU-bound Python: scale with processes (results/LOAD.md: 4 workers = 2.2x one).
ENV WEB_CONCURRENCY=4
# Hosting platforms pass the port in $PORT.
CMD ["sh", "-c", "exec uvicorn api.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --workers ${WEB_CONCURRENCY} --no-access-log"]
