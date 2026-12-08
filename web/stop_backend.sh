#!/usr/bin/env bash
# Stops this project's MCA backend (and only uvicorn processes serving backend.app.main).
if pkill -f "uvicorn backend.app.main:app"; then echo "stopped"; else echo "not running"; fi
