FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    SQLITE_DB_PATH=/data/release_gate.db

WORKDIR /app

RUN addgroup --system releasegate \
    && adduser --system --ingroup releasegate releasegate \
    && mkdir -p /data \
    && chown -R releasegate:releasegate /app /data

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY fixtures ./fixtures

# Persistent disks on Render/Fly mount at /data as root:root at runtime,
# so ensure /data exists and keep uvicorn writable without permission crashes.
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health', timeout=3)"

CMD ["sh", "-c", "mkdir -p /data && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips '*' --timeout-keep-alive 75"]
