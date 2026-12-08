#!/usr/bin/env python3
"""
Folder -> PostGIS, one table per Parquet file. Wrapper around load_parquet_to_postgis.py.

Every *.parquet file in the folder gets its own table, named after the file
(lower case, spaces/dots -> _), in the same schema:

    D:\\data\\parquets\\District Boundary.parquet  ->  osm_india.district_boundary
    D:\\data\\parquets\\villages.parquet           ->  osm_india.villages
    D:\\data\\parquets\\canals.parquet             ->  osm_india.canals

Each file is loaded separately, so one bad file does not block the others (unless --stop-on-error).

Usage:
    python load_folder_to_postgis.py FOLDER [FOLDER ...] [wrapper options] [loader options]

Wrapper options:
    --recursive        also take parquet files from sub-folders
    --prefix TEXT      put TEXT in front of every table name, e.g. --prefix mca_  -> mca_villages
    --stop-on-error    stop at the first file that fails (default: carry on, report at the end)

Every other option goes straight to load_parquet_to_postgis.py, e.g.
    --add-id  --pk osm_id  --schema S  --mode replace|append|fail  --force  --dry-run

Examples:
    python load_folder_to_postgis.py "D:\\data\\parquets" --add-id --dry-run
    python load_folder_to_postgis.py "D:\\data\\parquets" --add-id
    python load_folder_to_postgis.py "\\\\145.145.48.147\\projects\\MCA_DATA" --recursive --add-id --mode fail
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import load_parquet_to_postgis as loader  # noqa: E402

log = logging.getLogger("folder2pg")


def parquet_files(folder: Path, recursive: bool) -> list[Path]:
    pattern = "**/*.parquet" if recursive else "*.parquet"
    # skip hidden / temporary files such as .roads.parquet.tmp or anything under .work/
    return sorted(p for p in folder.glob(pattern)
                  if p.is_file() and not any(part.startswith(".") for part in p.relative_to(folder).parts))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 usage="%(prog)s FOLDER [FOLDER ...] [options] [loader options]")
    ap.add_argument("folders", nargs="+", help="folder(s) holding the parquet files")
    ap.add_argument("--recursive", action="store_true", help="include parquet files in sub-folders")
    ap.add_argument("--prefix", default="", help="text put in front of every table name")
    ap.add_argument("--stop-on-error", action="store_true", help="stop at the first failing file")
    a, loader_args = ap.parse_known_args()
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S")

    # folders written after a loader option land in loader_args; pull them back out
    stray = [x for x in loader_args if not x.startswith("-") and Path(x).is_dir()]
    if stray:
        a.folders += stray
        loader_args = [x for x in loader_args if x not in stray]
    if any(x in ("-t", "--table") for x in loader_args):
        ap.error("table names come from the file names here; use --prefix, or load_parquet_to_postgis.py "
                 "directly with -t to choose names")

    files = []
    for f in a.folders:
        d = Path(f)
        if not d.is_dir():
            ap.error(f"not a folder: {d}")
        found = parquet_files(d, a.recursive)
        if not found:
            log.warning("%s: no parquet files", d)
        files += found
    if not files:
        ap.error("no parquet files found in the given folder(s)")

    tables = [loader.launder(a.prefix + f.stem) for f in files]
    clashes = sorted({t for t in tables if tables.count(t) > 1})
    if clashes:
        for t in clashes:
            log.error("table %s would get: %s", t, ", ".join(str(f) for f, x in zip(files, tables) if x == t))
        ap.error("several files map to the same table name (see above); rename them, or merge them "
                 "with load_parquet_to_postgis.py ... -t <table>")

    log.info("%d file(s) -> %d table(s)", len(files), len(files))
    for f, t in zip(files, tables):
        log.info("  %s -> %s", f, t)

    ok, failed = [], []
    for i, (f, table) in enumerate(zip(files, tables), 1):
        log.info("==== [%d/%d] %s -> %s ====", i, len(files), f.name, table)
        t0 = time.time()
        old_argv = sys.argv
        sys.argv = [loader.__file__, str(f), "--table", table] + loader_args
        err = None
        try:
            loader.main()
        except SystemExit as e:          # argparse errors and the loader's guard aborts
            if e.code not in (None, 0):
                err = str(e.code)
        except Exception as e:           # connection / data errors
            err = repr(e)
        finally:
            sys.argv = old_argv
        if err:
            failed.append((f, table, err))
            log.error("[%d/%d] %s FAILED: %s", i, len(files), f.name, err)
            if a.stop_on_error:
                break
        else:
            ok.append((f, table, time.time() - t0))

    log.info("==== summary ====")
    for f, t, secs in ok:
        log.info("  OK      %-40s -> %s (%.0fs)", f.name, t, secs)
    for f, t, err in failed:
        log.info("  FAILED  %-40s -> %s : %s", f.name, t, err)
    skipped = len(files) - len(ok) - len(failed)
    log.info("%d loaded, %d failed%s", len(ok), len(failed), f", {skipped} not attempted" if skipped else "")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
