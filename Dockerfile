FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ALCOVIA_DATA_DIR=/app/data \
    ALCOVIA_ACTIONS_LOG=/var/lib/alcovia/actions_log.jsonl

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
COPY data ./data

RUN pip install --no-cache-dir . \
    && useradd --create-home --shell /bin/sh appuser \
    && mkdir -p /var/lib/alcovia \
    && chown -R appuser:appuser /app /var/lib/alcovia

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", 8000)}/health/ready').read()"

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
