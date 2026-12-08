#!/usr/bin/env bash
# Download ALL assets of any GitHub release to a destination folder.
# Without --yes it only prints the plan (file list + total size).
# Downloads to local temp first, verifies size vs GitHub API, then copies to dest.
# Never overwrites existing files on dest. Re-running resumes.
#
# Usage: download_release.sh --repo OWNER/REPO --tag TAG --dest DIR [--tmp DIR] [--yes]
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPO=""; TAG=""; DEST=""; TMP=""; GO=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) REPO="$2"; shift 2;;
    --tag) TAG="$2"; shift 2;;
    --dest) DEST="$2"; shift 2;;
    --tmp) TMP="$2"; shift 2;;
    --yes) GO=1; shift;;
    -h|--help) sed -n '2,10p' "$0"; exit 0;;
    *) echo "Unknown option: $1" >&2; exit 2;;
  esac
done
[[ -n "$REPO" && -n "$TAG" ]] || { echo "ERROR: --repo and --tag required." >&2; exit 2; }
[[ -n "$DEST" && -d "$DEST" && -w "$DEST" ]] || { echo "ERROR: --dest missing, not mounted, or not writable." >&2; exit 2; }
for c in curl python3; do command -v "$c" >/dev/null || { echo "ERROR: $c not found" >&2; exit 2; }; done

TMP="${TMP:-$PROJECT_ROOT/data/local/temp/${REPO##*/}_$TAG}"
mkdir -p "$TMP"
curl -fsSL "https://api.github.com/repos/$REPO/releases/tags/$TAG" -o "$TMP/release.json"
PLAN="$TMP/plan.tsv"
python3 -I -c "
import json,sys
for a in json.load(open(sys.argv[1]))['assets']:
    print(f\"{a['name']}\t{a['size']}\t{a['browser_download_url']}\")
" "$TMP/release.json" > "$PLAN"

COUNT=$(wc -l < "$PLAN")
echo "================ PLAN ================"
echo "Release: $REPO @ $TAG"
awk -F'\t' '{s+=$2} END{printf "Files: %d   Total: %.1f MB\n", NR, s/1e6}' "$PLAN"
echo "Temp   : $TMP"
echo "Target : $DEST"
echo "-------------------------------------"
awk -F'\t' '{printf "  %-60s %9.2f MB\n",$1,$2/1e6}' "$PLAN"
echo "====================================="
if [[ $GO -ne 1 ]]; then echo "Plan only. Re-run with --yes to download."; exit 0; fi

size_of() { stat -c %s "$1" 2>/dev/null || echo -1; }
i=0
while IFS=$'\t' read -r name size url; do
  i=$((i+1)); printf "[%d/%d] %s\n" "$i" "$COUNT" "$name"
  tgt="$DEST/$name"
  if [[ -e "$tgt" ]]; then
    [[ "$(size_of "$tgt")" == "$size" ]] && echo "  exists, size OK -> skip" \
      || echo "  WARNING: exists with different size; NOT overwriting."
    continue
  fi
  loc="$TMP/$name"
  [[ "$(size_of "$loc")" == "$size" ]] || curl -fsSL --retry 5 --retry-delay 3 -C - -o "$loc" "$url"
  [[ "$(size_of "$loc")" == "$size" ]] || { echo "  ERROR: size mismatch"; exit 1; }
  cp "$loc" "$tgt.part"
  [[ "$(size_of "$tgt.part")" == "$size" ]] || { echo "  ERROR: copy mismatch"; rm -f "$tgt.part"; exit 1; }
  mv "$tgt.part" "$tgt"
  rm -f "$loc"
done < "$PLAN"

README="$DEST/README.md"
if [[ ! -e "$README" ]]; then
  {
    echo "# $REPO release: $TAG"
    echo
    echo "- Source: https://github.com/$REPO/releases/tag/$TAG"
    echo "- Download date: $(date -I)"
    echo "- Licence: check the release page / repo (not verified by this script)"
    echo
    echo "## Files"
    awk -F'\t' '{printf "- %s (%d bytes)\n",$1,$2}' "$PLAN"
  } > "$README"
fi
echo "Done."
