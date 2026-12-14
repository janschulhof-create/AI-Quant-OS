# AI Quant OS runtime image: the orchestrator (scheduler + task workers + continuous research loop).
# No credentials are baked in; everything sensitive comes from the environment at run time.
ARG BASE_IMAGE=python:3.13-slim
ARG NODE_IMAGE=node:22-slim

# Stage 1: static export of the Next.js dashboard (served by the FastAPI backend; no Node.js at run time).
FROM ${NODE_IMAGE} AS frontend
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN NEXT_TELEMETRY_DISABLED=1 npm run build

FROM ${BASE_IMAGE}
# libgomp1: OpenMP runtime required by LightGBM / XGBoost wheels
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.11.32
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY config ./config
COPY --from=frontend /fe/out ./frontend/out
RUN uv sync --frozen --no-dev && useradd --uid 10001 --create-home aiq && mkdir -p data reports && chown aiq data reports
USER aiq
ENV AIQ_CONFIG_DIR=/app/config AIQ_DATA_DIR=/app/data AIQ_REPORTS_DIR=/app/reports
CMD ["/app/.venv/bin/aiq", "orchestrator", "--concurrency", "2", "--worker-id", "orchestrator-1"]
