# =============================================================================
# CareerLens — Production Backend Dockerfile
# Multi-stage build with non-root security and pre-cached offline embeddings
# =============================================================================

# -----------------------------------------------------------------------------
# Stage 1: Build virtual environment and pre-cache model
# -----------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS builder

WORKDIR /build

# Install compilation build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    git \
    && rm -rf /var/lib/apt/lists/*

# Create isolated Python virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install application dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Pre-cache local sentence-transformers embedding model; Chromium is opt-in (autofill disabled by default)
ARG INSTALL_PLAYWRIGHT_BROWSER=false
ENV HF_HOME=/opt/cache/huggingface \
    PLAYWRIGHT_BROWSERS_PATH=/opt/cache/ms-playwright
RUN mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}" && \
    python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')" && \
    if [ "${INSTALL_PLAYWRIGHT_BROWSER}" = "true" ]; then python -m playwright install chromium; fi

# -----------------------------------------------------------------------------
# Stage 2: Minimal Production Runtime
# -----------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runner

ARG INSTALL_PLAYWRIGHT_BROWSER=false

# Copy virtual environment and expose it on PATH before running runtime setup
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install minimal runtime dependencies (curl for probes + libpq5 for PostgreSQL; Chromium deps opt-in only)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libpq5 \
    && if [ "${INSTALL_PLAYWRIGHT_BROWSER}" = "true" ]; then python -m playwright install-deps chromium; fi \
    && rm -rf /var/lib/apt/lists/*

# Security: Create non-root unprivileged service account
RUN groupadd -g 10001 careerlens && \
    useradd -u 10001 -g careerlens -m -s /bin/bash careerlens

WORKDIR /app

# Copy pre-cached embeddings and Playwright Chromium binaries with non-root ownership
COPY --from=builder --chown=careerlens:careerlens /opt/cache/huggingface /app/.cache/huggingface
COPY --from=builder --chown=careerlens:careerlens /opt/cache/ms-playwright /app/.cache/ms-playwright

# Environment configuration
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/app/.cache/huggingface \
    HF_HUB_DISABLE_SYMLINKS_WARNING=1 \
    PLAYWRIGHT_BROWSERS_PATH=/app/.cache/ms-playwright \
    RESUME_UPLOAD_DIR=/app/data/uploads/resumes

# Prepare writable directories for non-root user
RUN mkdir -p /app/data/uploads/resumes && \
    chown -R careerlens:careerlens /app

# Copy application source code and migration scripts with appropriate ownership
COPY --chown=careerlens:careerlens app /app/app
COPY --chown=careerlens:careerlens alembic /app/alembic
COPY --chown=careerlens:careerlens alembic.ini /app/alembic.ini
COPY --chown=careerlens:careerlens pyproject.toml /app/pyproject.toml

# Switch to non-root execution
USER careerlens

# Expose internal backend application port (default 8000 for Compose; Render injects PORT)
EXPOSE 8000

# Container health probe using consistent effective port
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f "http://localhost:${PORT:-8000}/health" || exit 1

# Default entrypoint runs FastAPI with Uvicorn on effective port
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
