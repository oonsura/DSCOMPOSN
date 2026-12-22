#!/bin/sh
set -eu

DATA_DIR="${DJANGO_DATA_DIR:-/data}"
mkdir -p "${DATA_DIR}/media" "${DATA_DIR}/backups" "${DATA_DIR}/audit_logs"

case "${DATABASE_ENGINE:-sqlite}" in
    postgres*)
        DB_HOST="${DATABASE_HOST:-db}"
        DB_PORT="${DATABASE_PORT:-5432}"
        echo "Waiting for PostgreSQL at ${DB_HOST}:${DB_PORT}..."
        python -c "
import os, socket, sys, time
host = os.environ.get('DATABASE_HOST', 'db')
port = int(os.environ.get('DATABASE_PORT', '5432'))
deadline = time.time() + 30
while time.time() < deadline:
    try:
        with socket.create_connection((host, port), timeout=2):
            sys.exit(0)
    except OSError:
        time.sleep(1)
print(f'PostgreSQL not reachable at {host}:{port} within 30s', file=sys.stderr)
sys.exit(1)
"
        ;;
esac

if [ "${RUN_MIGRATIONS:-1}" != "0" ]; then
    python manage.py migrate --noinput
fi

exec python -m waitress \
    --host=0.0.0.0 \
    --port="${PORT:-8000}" \
    --threads="${WAITRESS_THREADS:-32}" \
    --connection-limit="${WAITRESS_CONNECTION_LIMIT:-500}" \
    --channel-timeout="${WAITRESS_CHANNEL_TIMEOUT:-60}" \
    dscomposn.wsgi:application
