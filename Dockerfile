# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

ARG INSTALL_POSTGRES=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY dscomposn/requirements.txt ./requirements.txt
RUN pip install --upgrade pip \
    && pip install -r requirements.txt \
    && if [ "${INSTALL_POSTGRES}" = "true" ]; then pip install "psycopg2-binary>=2.9"; fi


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    TZ=Asia/Bangkok \
    DJANGO_DATA_DIR=/data \
    DJANGO_DEBUG=0 \
    DJANGO_SERVE_MEDIA=1 \
    PORT=8000

RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app

COPY dscomposn/ /app/
COPY docker/entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh \
    && DJANGO_SECRET_KEY="build-only-ephemeral-collectstatic-key-not-for-runtime" \
       DJANGO_DATA_DIR=/tmp/dscomposn-build-data \
       python manage.py collectstatic --noinput \
    && rm -rf /tmp/dscomposn-build-data /app/.secret_key /app/db.sqlite3* \
    && groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/sh appuser \
    && mkdir -p /data/media /data/backups /data/audit_logs \
    && chown -R appuser:appuser /app /data

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import http.client, os, sys; hosts = [h.strip() for h in os.environ.get('DJANGO_ALLOWED_HOSTS', '').split(',') if h.strip() and h.strip() != '*']; host = hosts[0] if hosts else '127.0.0.1'; port = int(os.environ.get('PORT', '8000')); conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4); conn.request('GET', '/login/', headers={'Host': f'{host}:{port}'}); resp = conn.getresponse(); sys.exit(0 if resp.status in (200, 301, 302) else 1)"

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
