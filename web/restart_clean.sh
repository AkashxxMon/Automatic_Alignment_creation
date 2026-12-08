#!/usr/bin/env bash
# Restart the MCA tool with a clean slate.
#
#   web/restart_clean.sh              show what will be removed, ask you to type RESET, then clear everything and restart
#   web/restart_clean.sh --dry-run    only show what would be removed (changes nothing, does not stop the tool)
#   web/restart_clean.sh --temps-only keep your alignments and saved runs; clear only the temporary files, then restart
#   web/restart_clean.sh --yes        do not ask (for scripts)
#
# CLEARED
#   * everything users added in the MCA database: alignments (drawn, imported, joined, generated), saved runs and their results
#     (tables mca.alignments, mca.runs and the tables that hang off them)   [not with --temps-only]
#   * temporary files of recent runs: downloaded terrain / water-mask files (web/data/cache), unfinished downloads, uploads
#   * job records (kept in memory, so restarting the tool drops them)
# NEVER TOUCHED
#   * osm_india (the map data), the settings and rate tables (mca.params, mca.rates, mca.road_class, ...), the code, other databases
#
# Needs the database connection service "mca" (~/.pg_service.conf + ~/.pgpass). Starts the tool again on HOST:PORT (127.0.0.1:8020).
set -euo pipefail
cd "$(dirname "$0")"

DRY=0; TEMPS_ONLY=0; YES=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --temps-only) TEMPS_ONLY=1 ;;
    --yes) YES=1 ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "unknown option: $a (see --help)" >&2; exit 2 ;;
  esac
done

PSQL=(psql "service=mca" -w -X -At -v ON_ERROR_STOP=1)
DATA="$PWD/data"
URL="http://${HOST:-127.0.0.1}:${PORT:-8020}/api/health"

# 1. the database must answer before anything is stopped or deleted
if ! "${PSQL[@]}" -c "SELECT 1" >/dev/null 2>&1; then
  echo "Cannot connect to the database (service=mca). Nothing was changed." >&2
  exit 1
fi

# 2. what is there
echo "== In the database (schema mca)"
"${PSQL[@]}" -F ' : ' -c "SELECT '  alignments ('||source||')', count(*) FROM mca.alignments GROUP BY source ORDER BY source"
"${PSQL[@]}" -F ' : ' -c "SELECT '  saved runs', count(*) FROM mca.runs"
"${PSQL[@]}" -F ' : ' -c "SELECT '  scored lines', count(*) FROM mca.line_results"
echo "== Temporary files"
CACHE_N=$(find "$DATA/cache" -maxdepth 1 -type f \( -name 'dem_*' -o -name 'water_*' \) 2>/dev/null | wc -l)
CACHE_MB=$(du -sm "$DATA/cache" 2>/dev/null | cut -f1)
UP_N=$(find "$DATA/uploads" -mindepth 1 2>/dev/null | wc -l)
echo "  terrain / water files in web/data/cache : ${CACHE_N} (${CACHE_MB:-0} MB)"
echo "  upload leftovers in web/data/uploads    : ${UP_N}"
if curl -s -m 3 "$URL" >/dev/null 2>&1; then echo "  the tool is running now (it will be stopped and started again)"; else echo "  the tool is not running now (it will be started)"; fi

if [ "$TEMPS_ONLY" = 1 ]; then
  echo; echo "Mode: --temps-only (your alignments and saved runs are kept)"
else
  echo; echo "Mode: FULL RESET (alignments, saved runs and results will be deleted; this cannot be undone)"
fi
if [ "$DRY" = 1 ]; then echo "--dry-run: nothing was changed."; exit 0; fi

# 3. confirm
if [ "$YES" != 1 ]; then
  if [ "$TEMPS_ONLY" = 1 ]; then PROMPT="Clear the temporary files and restart? [y/N] "; WANT="y"
  else PROMPT="Type RESET to delete ALL user data and restart: "; WANT="RESET"; fi
  read -r -p "$PROMPT" ans
  if [ "$ans" != "$WANT" ]; then echo "Cancelled. Nothing was changed."; exit 1; fi
fi

# 4. stop the tool (running jobs end with it)
./stop_backend.sh || true
sleep 1

# 5. user data (only schema mca, only these tables and the ones that reference them)
if [ "$TEMPS_ONLY" != 1 ]; then
  "${PSQL[@]}" -c "TRUNCATE mca.alignments, mca.runs RESTART IDENTITY CASCADE" >/dev/null
  echo "cleared: alignments, runs and results"
fi

# 6. temporary files: only files this tool wrote, only under web/data
find "$DATA/cache" -maxdepth 1 -type f \( -name 'dem_*.tif' -o -name 'water_*.tif' -o -name '*.part' \) -delete 2>/dev/null || true
if [ -d "$DATA/uploads" ]; then find "$DATA/uploads" -mindepth 1 -delete 2>/dev/null || true; fi
echo "cleared: cached terrain/water files, unfinished downloads, uploads"

# 7. start again and wait until it answers
mkdir -p "$DATA"
nohup ./run_backend.sh > "$DATA/backend.log" 2>&1 &
for _ in $(seq 1 30); do
  if curl -s -m 2 "$URL" >/dev/null 2>&1; then echo; echo "Restarted: $URL"; curl -s "$URL"; echo; exit 0; fi
  sleep 1
done
echo "The tool did not answer within 30 s. See $DATA/backend.log" >&2
exit 1
