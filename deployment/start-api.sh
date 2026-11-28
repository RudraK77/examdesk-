#!/bin/sh
set -eu
if [ -n "${MIGRATION_DATABASE_URL:-}" ]; then
    DATABASE_URL="$MIGRATION_DATABASE_URL" python manage.py migrate --noinput
    unset MIGRATION_DATABASE_URL
else
    python manage.py migrate --noinput
fi
exec gunicorn backend.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --workers "${WEB_CONCURRENCY:-2}" --threads 4 --timeout 30 --access-logfile - --error-logfile -
