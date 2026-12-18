# =============================================================================
# CareerLens — Standalone Playwright Browser Automation Worker Dockerfile
# Intended for a dedicated worker container with >= 1 GB RAM (NOT Render Free).
# =============================================================================

FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/app/.cache/ms-playwright

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt && \
    mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}" && \
    python -m playwright install chromium && \
    python -m playwright install-deps chromium

RUN groupadd -g 10001 worker && \
    useradd -u 10001 -g worker -m -s /bin/bash worker && \
    chown -R worker:worker /app

COPY --chown=worker:worker app /app/app

USER worker

EXPOSE 8100

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health', timeout=3)" || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8100}"]
