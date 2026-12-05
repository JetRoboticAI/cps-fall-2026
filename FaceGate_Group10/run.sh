#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ "${1:-start}" = setup ]; then
    exec python3 setup.py
fi
if [ ! -x .venv/bin/python ]; then
    echo 'Please run: sh run.sh setup'
    exit 1
fi
exec .venv/bin/python manage.py "${@:-start}"
