#!/bin/sh
set -eu
python manage.py migrate --noinput
exec gunicorn backend.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --workers "${WEB_CONCURRENCY:-2}" --threads 4 --timeout 30 --access-logfile - --error-logfile -
