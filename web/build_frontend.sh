#!/usr/bin/env bash
# Rebuilds web/frontend/dist (type-check + production build) and copies the MapLibre worker next to the app script.
set -euo pipefail
cd "$(dirname "$0")/frontend"
npm run build
cp node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs dist/assets/ 2>/dev/null || true
