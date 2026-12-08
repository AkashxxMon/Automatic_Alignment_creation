#!/usr/bin/env bash
# Download Google Open Buildings India 2023 (GOBI-2023) from the GitHub release
# to a network folder. Safe by default: without --yes it only prints the plan.
#
# Flow: plan -> download to LOCAL temp (resumable) -> verify size vs GitHub API
#       -> copy to share as .part -> rename. Never overwrites files on the share.
#
# Usage:
#   download_gobi2023.sh --dest /path/to/Footprint [options]
#
# Options:
#   --dest DIR      Destination folder (the mounted SMB "Footprint" folder).
#   --tmp DIR       Local temp folder (default: <project>/data/local/temp/gobi2023)
#   --bbox a,b,c,d  Only parquet files overlapping minx,miny,maxx,maxy (lon/lat, EPSG:4326)
#   --with-pmtiles  Also include the 13 .pmtiles viewer files (~25 GB, not needed)
#   --yes           Actually download. Without it: plan only.
set -euo pipefail

REPO="ramSeraph/indian_buildings"
TAG="GOBI-2023"
SUB="google_open_buildings_india_2023"
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

DEST=""; TMP="$PROJECT_ROOT/data/local/temp/gobi2023"; BBOX=""; PMTILES=0; GO=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dest) DEST="$2"; shift 2;;
    --tmp) TMP="$2"; shift 2;;
    --bbox) BBOX="$2"; shift 2;;
    --with-pmtiles) PMTILES=1; shift;;
    --yes) GO=1; shift;;
    -h|--help) sed -n '2,20p' "$0"; exit 0;;
    *) echo "Unknown option: $1" >&2; exit 2;;
  esac
done

[[ -n "$DEST" ]] || { echo "ERROR: --dest is required (mounted Footprint folder)." >&2; exit 2; }
[[ -d "$DEST" ]] || { echo "ERROR: $DEST does not exist / share not mounted." >&2; exit 2; }
[[ -w "$DEST" ]] || { echo "ERROR: $DEST is not writable." >&2; exit 2; }
for c in curl python3; do command -v "$c" >/dev/null || { echo "ERROR: $c not found" >&2; exit 2; }; done

RAW="$DEST/$SUB/raw"
mkdir -p "$TMP"
API_JSON="$TMP/release.json"
META="$TMP/google-open-buildings-india-2023.parquet.meta.json"
PLAN="$TMP/plan.tsv"

echo "==> Reading release metadata from GitHub API"
curl -fsSL "https://api.github.com/repos/$REPO/releases/tags/$TAG" -o "$API_JSON"

# meta.json (6 KB) is needed to filter by bbox
if [[ -n "$BBOX" ]]; then
  curl -fsSL "https://github.com/$REPO/releases/download/$TAG/google-open-buildings-india-2023.parquet.meta.json" -o "$META"
fi

python3 -I - "$API_JSON" "$META" "$BBOX" "$PMTILES" > "$PLAN" <<'PY'
import json, sys, os
api, meta, bbox, pm = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "1"
assets = json.load(open(api))["assets"]
ext = json.load(open(meta))["extents"] if bbox else {}
if bbox:
    bx0, by0, bx1, by1 = map(float, bbox.split(","))
for a in assets:
    n = a["name"]
    if n.endswith(".pmtiles") and not pm: continue
    if n.endswith(".parquet") and bbox:
        e = ext.get(n)
        if e is None or e["maxx"] < bx0 or e["minx"] > bx1 or e["maxy"] < by0 or e["miny"] > by1:
            continue
    print(f"{n}\t{a['size']}\t{a['browser_download_url']}")
PY

COUNT=$(wc -l < "$PLAN")
TOTAL=$(awk -F'\t' '{s+=$2} END{printf "%.2f", s/1e9}' "$PLAN")
echo
echo "================ PLAN ================"
echo "Release : $REPO @ $TAG"
echo "Files   : $COUNT   Total: $TOTAL GB"
echo "Filter  : bbox=${BBOX:-none}  pmtiles=$([[ $PMTILES == 1 ]] && echo yes || echo no)"
echo "Temp    : $TMP   (needs >= $TOTAL GB free if downloading all at once)"
echo "Target  : $RAW"
echo "-------------------------------------"
awk -F'\t' '{printf "  %-62s %9.1f MB\n",$1,$2/1e6}' "$PLAN"
echo "====================================="
df -h "$TMP" | tail -1 | awk '{print "Local free space: "$4}'

if [[ $GO -ne 1 ]]; then
  echo "Plan only. Re-run with --yes to download."
  exit 0
fi

mkdir -p "$RAW"
size_of() { stat -c %s "$1" 2>/dev/null || echo -1; }

i=0
while IFS=$'\t' read -r name size url; do
  i=$((i+1)); echo; echo "[$i/$COUNT] $name"
  tgt="$RAW/$name"
  if [[ -e "$tgt" ]]; then
    if [[ "$(size_of "$tgt")" == "$size" ]]; then echo "  on share, size OK -> skip"
    else echo "  WARNING: exists on share with DIFFERENT size; NOT overwriting. Remove it manually to retry."; fi
    continue
  fi
  loc="$TMP/$name"
  if [[ "$(size_of "$loc")" != "$size" ]]; then
    curl -fL --retry 5 --retry-delay 5 -C - -o "$loc" "$url"
  fi
  [[ "$(size_of "$loc")" == "$size" ]] || { echo "  ERROR: size mismatch after download (expected $size)"; exit 1; }
  echo "  verified $size bytes; copying to share"
  cp "$loc" "$tgt.part"
  [[ "$(size_of "$tgt.part")" == "$size" ]] || { echo "  ERROR: copy size mismatch"; rm -f "$tgt.part"; exit 1; }
  mv "$tgt.part" "$tgt"
  rm -f "$loc"   # local temp copy only; the share copy is kept
done < "$PLAN"

README="$DEST/$SUB/README.md"
if [[ ! -e "$README" ]]; then
  {
    echo "# Google Open Buildings India 2023 (with 2.5D heights)"
    echo
    echo "- Source release: https://github.com/$REPO/releases/tag/$TAG"
    echo "- Code: https://github.com/$REPO/tree/main/google"
    echo "- Download date: $(date -I)"
    echo "- Licence: CC BY 4.0 or ODbL 1.0 (user's choice) -- chosen: TODO"
    echo "- Attribution: Google Open Buildings India 2023 and Open Buildings 2.5D Temporal Dataset"
    echo "- Format: GeoParquet, EPSG:4326 (per processing script; verify), polygons"
    echo "- Fields: confidence, presence, height, covered (0 = no height data; height=0), bbox cols"
    echo "- Filter used: bbox=${BBOX:-none}"
    echo
    echo "## Files"
    awk -F'\t' '{printf "- %s (%d bytes)\n",$1,$2}' "$PLAN"
  } > "$README"
  echo "README written: $README"
fi
echo; echo "Done."
