FROM python:3.12-slim-bookworm

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy
WORKDIR /app
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# Playwright's bundled Node needs libatomic1 on Arm64.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && .venv/bin/playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY prompts ./prompts
COPY sloppypic ./sloppypic
RUN uv sync --frozen --no-dev \
    && useradd --create-home app \
    && mkdir /data \
    && chown app /data

USER app
ENV PATH="/app/.venv/bin:$PATH" \
    SLOPPYPIC_BYOK_ONLY=1 \
    SLOPPYPIC_DATABASE=/data/sloppypic.db \
    SLOPPYPIC_MODELS=/data/models \
    SLOPPYPIC_RUNS_DIR=/data/runs
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4)"]
# Only Caddy can reach this port, so its forwarded scheme and host can be trusted.
CMD ["uvicorn", "sloppypic.web:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "5"]
