# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim AS ui
WORKDIR /build/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 VEXORA_DATA_DIR=/data
WORKDIR /app
RUN groupadd --system --gid 10001 vexora \
 && useradd --system --uid 10001 --gid 10001 --no-create-home vexora \
 && mkdir -p /data /telegram-state \
 && chown 10001:10001 /data /telegram-state
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY vexora/ ./vexora/
COPY --from=ui /build/ui/dist/ ./ui/dist/
USER 10001:10001
EXPOSE 8765
CMD ["python","-m","vexora","--host","0.0.0.0","--port","8765"]
