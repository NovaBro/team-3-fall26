#!/bin/bash
# App deploys download DBs in prebuild; immutable replacement instances also
# skip leader_only container_commands. Migrate here so every new instance gets
# schema updates (pending_email, dietlabel, …) before the app starts.
set -eu
cd /var/app/staging
export DJANGO_SETTINGS_MODULE="${DJANGO_SETTINGS_MODULE:-nycfood.settings}"
source /var/app/venv/*/bin/activate
# community first: its 0011 reads restaurant data that search/0008 deletes.
python manage.py migrate --database=community --noinput
python manage.py migrate --database=users --noinput
# Copies accounts out of nyc_food.db only while users.db has none.
python manage.py move_accounts_db || true
python manage.py migrate --noinput
chown -R webapp:webapp /var/app/staging/database
