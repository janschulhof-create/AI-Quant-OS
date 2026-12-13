# AI Quant OS runtime image: the orchestrator (scheduler + task workers + continuous research loop).
# No credentials are baked in; everything sensitive comes from the environment at run time.
ARG BASE_IMAGE=python:3.13-slim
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
RUN uv sync --frozen --no-dev && useradd --uid 10001 --create-home aiq && mkdir -p data reports && chown aiq data reports
USER aiq
ENV AIQ_CONFIG_DIR=/app/config AIQ_DATA_DIR=/app/data AIQ_REPORTS_DIR=/app/reports
CMD ["/app/.venv/bin/aiq", "orchestrator", "--concurrency", "2", "--worker-id", "orchestrator-1"]
