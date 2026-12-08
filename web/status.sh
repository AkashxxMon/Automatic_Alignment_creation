#!/usr/bin/env bash
# Is the MCA backend running?
URL="http://${HOST:-127.0.0.1}:${PORT:-8020}/api/health"
curl -s -m 5 "$URL" && echo || echo "not running ($URL)"
