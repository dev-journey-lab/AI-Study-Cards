FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Copy only runtime backend, guardrail helper, and static HTML pages
COPY backend ./backend
COPY scripts/verify_ai_guardrails.py ./scripts/verify_ai_guardrails.py
COPY *.html ./

# Run as non-root and pre-create writable SQLite volume mount point
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app/data

USER appuser

# Documentation only; actual host port binding is configured via -p or compose.yaml
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=2)"]

ENTRYPOINT ["python3", "backend/study_api.py"]
CMD ["--host", "0.0.0.0", "--port", "8787", "--db", "/app/data/study_progress.db"]
