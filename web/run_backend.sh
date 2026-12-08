#!/usr/bin/env bash
# Starts the MCA tool: the API and, if web/frontend/dist exists, the built frontend, on one port.
# HOST (default 127.0.0.1) and PORT (default 8020) can be set; pass --reload while developing.
# Python environment: ../.env (override with MCA_PYTHON). Database: libpq service "mca" (see ~/.pg_service.conf).
cd "$(dirname "$0")"
PY="${MCA_PYTHON:-../.env/bin/python}"
exec "$PY" -m uvicorn backend.app.main:app --app-dir . --host "${HOST:-127.0.0.1}" --port "${PORT:-8020}" "$@"
