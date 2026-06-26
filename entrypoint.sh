#!/bin/sh
set -e

echo "==> Waiting for database..."
python - <<'EOF'
import os, time, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'spam_classifier_project.settings')
django.setup()
from django.db import connection
for attempt in range(30):
    try:
        connection.ensure_connection()
        print("Database is ready.")
        break
    except Exception:
        print(f"  Attempt {attempt + 1}/30: database not ready, retrying...")
        time.sleep(2)
else:
    print("ERROR: database never became ready.")
    exit(1)
EOF

echo "==> Running migrations..."
python manage.py migrate --noinput

echo "==> Collecting static files..."
python manage.py collectstatic --noinput --clear

echo "==> Starting application..."
exec "$@"
