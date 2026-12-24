# ── Stage 1: frontend ─────────────────────────────────────
FROM oven/bun:1-alpine AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/bun.lock* ./
RUN bun install
COPY frontend/ ./
RUN bun run build

# Bot API 10.5, Alpine binaries for amd64 and arm64.
FROM aiogram/telegram-bot-api@sha256:c52cbc16f7a876de59a95fa251bc7d3d62c1c63f4fbc689454c8dfc246a666e9 AS bot-api

# ── Runtime ───────────────────────────────────────────────
FROM python:3.12-alpine
WORKDIR /app
COPY --from=bot-api /usr/local/bin/telegram-bot-api /usr/local/bin/
RUN apk add --no-cache libstdc++ proxychains-ng \
    && telegram-bot-api --version && test -r /usr/lib/libproxychains4.so
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=frontend-build /app/frontend/dist ./frontend/dist
ENV FRONTEND=/app/frontend/dist
ENV PORT=6101
ENV DB_PATH=/app/data/ipastore.db
ENV DATA_DIR=/app/data
RUN mkdir -p /app/data
EXPOSE 6101
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://localhost:' + os.environ['PORT'] + '/healthz')" || exit 1
CMD ["python", "run_prod.py"]
