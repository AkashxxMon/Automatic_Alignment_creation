#!/usr/bin/env python3
"""
Load any (Geo)Parquet files into PostGIS - one table per file, in the same schema as the OSM pipeline.

  python load_parquet_to_postgis.py FILE_OR_DIR [FILE_OR_DIR ...] [options]

  - Table name = file name (laundered: lower case, non-alphanumerics -> _), or set with --table.
  - Several files -> ONE table: give them one --table name, e.g.
      python load_parquet_to_postgis.py roads_part1.parquet roads_part2.parquet -t roads_india --pk osm_id
    Columns are combined (missing ones are NULL), and with --pk/--dedupe rows present in both
    parts (features crossing the split line) are kept once.
  - Data without a unique ID (non-OSM): --add-id adds an auto-numbered primary key 'gid'.
  - Columns and types come from the Parquet schema; nested types (list/struct/map) become jsonb.
  - Geometry columns come from the GeoParquet 'geo' metadata (WKB): geometry type and EPSG are used
    when available (default 4326). The primary geometry column is renamed to 'geom' (--geom-name).
    Without 'geo' metadata, a binary column named geometry/geom/wkb_geometry is treated as WKB in EPSG:4326.
  - A GiST index is built on every geometry column; --pk adds a primary key.

  --mode replace (default): load into <schema>_stage.<table>, then swap into <schema>.<table> in one
                            transaction (readers see old rows until COMMIT). A drop of >50% rows aborts
                            unless --force.
  --mode append           : COPY straight into the existing table (created if missing).
  --mode fail             : stop if the table already exists.
  --dry-run               : print the CREATE TABLE statements, touch nothing.

Connection: PG_DSN or PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD, read from the environment or from
.env next to this script (or --env-file). Same .env as osm_features_pipeline.py.

Needs: pip install pyarrow "psycopg[binary]"
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

log = logging.getLogger("pq2pg")
BATCH = 50_000
WKB_NAMES = ("geometry", "geom", "wkb_geometry", "the_geom")


# --------------------------------------------------------------------------- config
def load_env_file(path: Path):
    """KEY=value lines, '#' comments, optional quotes; existing environment wins."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, val)


def launder(name: str) -> str:
    n = re.sub(r"[^0-9a-zA-Z_]+", "_", name.strip()).strip("_").lower() or "col"
    return f"_{n}" if n[0].isdigit() else n[:63]


# --------------------------------------------------------------------------- progress
class Progress:
    """Live progress for the COPY phase: percent, rows done/total, rows/s, elapsed, ETA.
    Interactive terminal -> one line updated in place; otherwise a log line every ~30 s."""

    def __init__(self, total: int, label: str):
        self.total, self.label, self.done = max(total, 1), label, 0
        self.t0 = self.last = time.time()
        self.tty = sys.stderr.isatty()
        self.interval = 1.0 if self.tty else 30.0

    @staticmethod
    def _fmt(sec: float) -> str:
        sec = int(sec)
        return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"

    def _line(self) -> str:
        el = time.time() - self.t0
        rate = self.done / el if el > 0 else 0
        eta = (self.total - self.done) / rate if rate > 0 else 0
        pct = min(100.0, 100.0 * self.done / self.total)
        bar = "#" * int(pct / 4) + "-" * (25 - int(pct / 4))
        return (f"{self.label} [{bar}] {pct:5.1f}%  {self.done:,}/{self.total:,} rows  "
                f"{rate:,.0f} rows/s  elapsed {self._fmt(el)}  ETA {self._fmt(eta)}")

    def add(self, n: int):
        self.done += n
        now = time.time()
        if now - self.last >= self.interval:
            self.last = now
            if self.tty:
                sys.stderr.write("\r" + self._line() + "   ")
                sys.stderr.flush()
            else:
                log.info(self._line())

    def finish(self):
        if self.tty:
            sys.stderr.write("\r" + self._line() + "   \n")
            sys.stderr.flush()
        else:
            log.info(self._line())


PROG: Progress | None = None


def start_progress(parts, label: str):
    global PROG
    PROG = Progress(sum(pq.ParquetFile(p).metadata.num_rows for p, _ in parts), label)


def end_progress():
    global PROG
    if PROG is not None:
        PROG.finish()
    PROG = None


def say(msg: str, *args):
    """log.info that does not collide with the in-place progress line"""
    if PROG is not None and PROG.tty:
        sys.stderr.write("\r" + " " * 140 + "\r")
    log.info(msg, *args)


# --------------------------------------------------------------------------- schema mapping
def pg_type(t: pa.DataType) -> tuple[str, str]:
    """-> (postgres type, value kind) ; kind: plain | json | bytes"""
    if pa.types.is_dictionary(t):
        return pg_type(t.value_type)
    if pa.types.is_boolean(t):
        return "boolean", "plain"
    if pa.types.is_int8(t) or pa.types.is_int16(t) or pa.types.is_uint8(t):
        return "smallint", "plain"
    if pa.types.is_int32(t) or pa.types.is_uint16(t):
        return "integer", "plain"
    if pa.types.is_int64(t) or pa.types.is_uint32(t):
        return "bigint", "plain"
    if pa.types.is_uint64(t):
        return "numeric(20,0)", "plain"
    if pa.types.is_float16(t) or pa.types.is_float32(t):
        return "real", "plain"
    if pa.types.is_float64(t):
        return "double precision", "plain"
    if pa.types.is_decimal(t):
        return f"numeric({t.precision},{t.scale})", "plain"
    if pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_null(t):
        return "text", "plain"
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return "bytea", "bytes"
    if pa.types.is_date(t):
        return "date", "plain"
    if pa.types.is_timestamp(t):
        return ("timestamptz" if t.tz else "timestamp"), "plain"
    if pa.types.is_time(t):
        return "time", "plain"
    if pa.types.is_duration(t):
        return "interval", "plain"
    if pa.types.is_nested(t):              # list / struct / map
        return "jsonb", "json"
    return "text", "plain"


def crs_epsg(crs) -> int:
    """GeoParquet crs (PROJJSON / string / missing) -> EPSG code; missing = OGC:CRS84 -> 4326."""
    if crs is None:
        return 4326
    if isinstance(crs, dict):
        ident = crs.get("id") or {}
        if str(ident.get("authority", "")).upper() == "EPSG" and str(ident.get("code", "")).isdigit():
            return int(ident["code"])
        if str(ident.get("authority", "")).upper() == "OGC" and str(ident.get("code")) in ("CRS84", "CRS84h"):
            return 4326
    if isinstance(crs, str):
        m = re.search(r"EPSG[:\s\"]*,?\s*\"?(\d+)", crs, re.I)
        if m:
            return int(m.group(1))
        if "CRS84" in crs:
            return 4326
    raise ValueError(f"cannot work out an EPSG code from crs={str(crs)[:120]}; reproject the file to EPSG:4326 first")


def finalize_geom(c: dict):
    """Decide the PostGIS geometry type from the set of GeoParquet geometry_types.
    one type -> that type ; X + MultiX -> MultiX (singles wrapped with ST_Multi after COPY) ;
    anything else / unknown -> generic Geometry.
    Sets c['type'] (type used for COPY) and c['final'] / c['promote']."""
    types = {t.replace(" ", "") for t in c["gtypes"]}
    families = {t.removeprefix("Multi") for t in types}
    srid = c["srid"]
    if len(types) == 1:
        final, promote = types.pop(), False
    elif len(families) == 1 and types:
        final, promote = "Multi" + families.pop(), True
    else:
        final, promote = "Geometry", False
    c["final"] = f"geometry({final}, {srid})"
    c["promote"] = promote
    c["type"] = f"geometry(Geometry, {srid})" if promote else c["final"]


def plan_table(path: Path, geom_name: str):
    """Inspect one Parquet file -> list of column specs."""
    pf = pq.ParquetFile(path)
    schema = pf.schema_arrow
    meta = schema.metadata or {}
    geo = json.loads(meta[b"geo"]) if b"geo" in meta else None

    geo_cols, skip = {}, set()
    if geo:
        for spec in geo.get("columns", {}).values():   # GeoParquet 1.1 bbox helper columns
            for part in (spec.get("covering") or {}).get("bbox", {}).values():
                if isinstance(part, list) and part:
                    skip.add(part[0])
        for name, spec in geo.get("columns", {}).items():
            enc = spec.get("encoding", "WKB").upper()
            if enc != "WKB":
                raise ValueError(f"{path.name}: geometry column {name} uses {enc} encoding; only WKB is supported")
            geo_cols[name] = (set(spec.get("geometry_types") or []), crs_epsg(spec.get("crs")))
        primary = geo.get("primary_column")
    else:
        primary = next((f.name for f in schema if f.name.lower() in WKB_NAMES
                        and (pa.types.is_binary(f.type) or pa.types.is_large_binary(f.type))), None)
        if primary:
            geo_cols[primary] = (set(), 4326)

    cols, used = [], set()
    for f in schema:
        if f.name in skip:
            continue
        if f.name in geo_cols:
            gtypes, srid = geo_cols[f.name]
            pg_name = geom_name if f.name == primary else launder(f.name)
            sqltype, kind = None, "geom"
        else:
            pg_name = launder(f.name)
            sqltype, kind = pg_type(f.type)
        base, i = pg_name, 2
        while pg_name in used:                       # e.g. 'Name' and 'name'
            pg_name, i = f"{base}_{i}", i + 1
        used.add(pg_name)
        c = {"src": f.name, "name": pg_name, "type": sqltype, "kind": kind}
        if kind == "geom":
            c.update(gtypes=gtypes, srid=srid)
            finalize_geom(c)
        cols.append(c)
    return cols, pf.metadata.num_rows


# --------------------------------------------------------------------------- load
def create_table(conn, ident, cols, pk, final=True):
    from psycopg import sql
    defs = sql.SQL(", ").join(sql.SQL("{} {}").format(
        sql.Identifier(c["name"]), sql.SQL(c.get("final", c["type"]) if final else c["type"])) for c in cols)
    conn.execute(sql.SQL("CREATE TABLE {} ({})").format(ident, defs))
    if pk:
        conn.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY ({})").format(ident, sql.Identifier(pk)))
    for c in cols:
        if c["kind"] == "geom":
            conn.execute(sql.SQL("CREATE INDEX ON {} USING gist ({})").format(ident, sql.Identifier(c["name"])))


def copy_rows(conn, ident, path: Path, cols) -> int:
    from psycopg import sql
    col_list = sql.SQL(", ").join(sql.Identifier(c["name"]) for c in cols)
    convert = []
    for c in cols:
        if c["kind"] == "geom":
            convert.append(lambda v: v.hex() if v is not None else None)
        elif c["kind"] == "json":
            convert.append(lambda v: json.dumps(v, ensure_ascii=False, default=str) if v is not None else None)
        else:
            convert.append(None)
    srcs = [c["src"] for c in cols]
    n = 0
    with conn.cursor() as cur:
        with cur.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(ident, col_list)) as cp:
            for batch in pq.ParquetFile(path).iter_batches(batch_size=BATCH, columns=srcs):
                for r in batch.to_pylist():
                    cp.write_row([fn(r[s]) if fn else r[s] for s, fn in zip(srcs, convert)])
                    n += 1
                if PROG is not None:
                    PROG.add(len(batch))
                elif n % 1_000_000 < BATCH:
                    log.info("  ... %s rows", f"{n:,}")
    return n


INT_RANK = {"smallint": 1, "integer": 2, "bigint": 3}
FLOAT_RANK = {"real": 1, "double precision": 2}


def merge_columns(table: str, parts):
    """parts: [(path, cols)] -> one column list for the table (union by name, in first-seen order).
    Compatible types are widened (smallint<integer<bigint, real<double, int+float -> double);
    geometry X + MultiX -> MultiX, other mixes -> generic Geometry; different SRIDs are an error."""
    merged, where = {}, {}
    for path, cols in parts:
        for c in cols:
            n = c["name"]
            if n not in merged:
                merged[n], where[n] = dict(c), path.name
                continue
            m, a, b = merged[n], merged[n]["type"], c["type"]
            if m["kind"] == "geom" and c["kind"] == "geom":
                if m["srid"] != c["srid"]:
                    raise SystemExit(f"{table}: column {n} is EPSG:{m['srid']} in {where[n]} but EPSG:{c['srid']} "
                                     f"in {path.name}; reproject one file so both use the same CRS")
                # unknown types in either file -> generic; else union of both files' types
                m["gtypes"] = (m["gtypes"] | c["gtypes"]) if (m["gtypes"] and c["gtypes"]) else set()
                finalize_geom(m)
                continue
            if a == b:
                continue
            if m["kind"] == "geom" or c["kind"] == "geom":
                raise SystemExit(f"{table}: column {n} is geometry in one file but {a if c['kind']=='geom' else b} "
                                 f"in the other")
            elif a in INT_RANK and b in INT_RANK:
                m["type"] = max(a, b, key=INT_RANK.get)
            elif {a, b} <= set(INT_RANK) | set(FLOAT_RANK):
                m["type"] = "double precision"
            else:
                raise SystemExit(f"{table}: column {n} is {a} in {where[n]} but {b} in {path.name}; "
                                 f"the files are not compatible")
    return list(merged.values())


def add_id_column(conn, ident, name):
    from psycopg import sql
    conn.execute(sql.SQL("ALTER TABLE {} ADD COLUMN {} bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY")
                 .format(ident, sql.Identifier(name)))


def fix_geometry_column(conn, st, table: str, c: dict, keep_z: bool):
    """The file's declared geometry type was wrong (e.g. says 2D MultiPolygon but holds Polygon Z).
    Data is in a generic geometry column: look at what is really there and convert in one ALTER."""
    from psycopg import sql
    col = sql.Identifier(c["name"])
    rows = conn.execute(sql.SQL(
        "SELECT DISTINCT replace(ST_GeometryType({c}), 'ST_', ''), ST_NDims({c}) FROM {t} WHERE {c} IS NOT NULL"
    ).format(c=col, t=st)).fetchall()
    types = {r[0] for r in rows}
    has_z = any(r[1] >= 3 for r in rows)
    families = {t.removeprefix("Multi") for t in types}
    declared_multi = "(Multi" in c.get("final", "")
    if len(families) == 1:
        fam = families.pop()
        base = ("Multi" + fam) if (declared_multi or any(t.startswith("Multi") for t in types)) else fam
        multi = base.startswith("Multi")
    else:
        base, multi = "Geometry", False
    expr = sql.SQL("{}").format(col)
    if has_z and keep_z:
        expr, base = sql.SQL("ST_Force3D({})").format(expr), base + "Z"
    elif has_z:
        expr = sql.SQL("ST_Force2D({})").format(expr)
    if multi:
        expr = sql.SQL("ST_Multi({})").format(expr)
    final = f"geometry({base}, {c['srid']})"
    log.warning("%s: %s really holds %s%s; storing as %s%s", table, c["name"], ", ".join(sorted(types)) or "nothing",
                " with Z" if has_z else "", final,
                " (Z dropped - use --keep-z to keep it)" if has_z and not keep_z else "")
    conn.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {} TYPE {} USING {}").format(st, col, sql.SQL(final), expr))
    c["final"], c["type"], c["promote"] = final, final, False


def load_table(conn, table: str, schema: str, parts, cols, mode: str, pk: str | None,
               dedupe: str | None, force: bool, add_id: str | None = None, keep_z: bool = False):
    """Load one or more Parquet files (parts = [(path, file_cols)]) into <schema>.<table>."""
    from psycopg import sql
    stage = f"{schema}_stage"
    tgt = sql.Identifier(schema, table)
    exists = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f'"{schema}"."{table}"',)).fetchone()[0]
    key = dedupe or pk
    t0 = time.time()

    if mode == "fail" and exists:
        raise SystemExit(f"{schema}.{table} already exists (--mode fail)")

    if mode == "append":
        if not exists:
            create_table(conn, tgt, cols, pk)
            if add_id:
                add_id_column(conn, tgt, add_id)     # existing rows none; COPY fills it automatically
        start_progress(parts, f"{table}")
        with conn.transaction():
            if any(c.get("promote") for c in cols):
                tmp = sql.Identifier("pg_temp", f"_load_{table}")
                conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(tmp))
                create_table(conn, tmp, cols, None, final=False)
                n = sum(copy_rows(conn, tmp, p, fc) for p, fc in parts)
                names = sql.SQL(", ").join(sql.Identifier(c["name"]) for c in cols)
                exprs = sql.SQL(", ").join(
                    sql.SQL("ST_Multi({})").format(sql.Identifier(c["name"])) if c.get("promote")
                    else sql.Identifier(c["name"]) for c in cols)
                conn.execute(sql.SQL("INSERT INTO {} ({}) SELECT {} FROM {}").format(tgt, names, exprs, tmp))
                conn.execute(sql.SQL("DROP TABLE {}").format(tmp))
            else:
                n = sum(copy_rows(conn, tgt, p, fc) for p, fc in parts)
        end_progress()
        conn.execute(sql.SQL("ANALYZE {}").format(tgt))
        log.info("%s.%s: appended %s rows from %d file(s) (%.0fs)", schema, table, f"{n:,}", len(parts), time.time() - t0)
        return

    # replace / new table: load every part into one stage table, de-duplicate, check, swap
    import psycopg
    st = sql.Identifier(stage, table)
    conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(stage)))

    def stage_and_copy():
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(st))
        conn.execute(sql.SQL("CREATE TABLE {} ({})").format(st, sql.SQL(", ").join(
            sql.SQL("{} {}").format(sql.Identifier(c["name"]), sql.SQL(c["type"])) for c in cols)))
        total = 0
        start_progress(parts, f"{table}")
        try:
            for i, (p, fc) in enumerate(parts, 1):
                k = copy_rows(conn, st, p, fc)
                say("[file %d/%d] %s: %s rows -> %s.%s", i, len(parts), p.name, f"{k:,}", stage, table)
                total += k
        finally:
            end_progress()
        return total

    try:
        n = stage_and_copy()
        mismatched = []
    except (psycopg.errors.InvalidParameterValue, psycopg.errors.DataException) as e:
        # file metadata says one geometry type/dimension, the data holds another (e.g. hidden Z values)
        msg = str(e).splitlines()[0]
        if "eometry" not in msg:
            raise
        log.warning("%s: %s -> the file's declared geometry type is wrong; reloading with a generic "
                    "geometry column and fixing it afterwards", table, msg)
        mismatched = [c for c in cols if c["kind"] == "geom"]
        for c in mismatched:
            c["type"] = f"geometry(Geometry, {c['srid']})"
        n = stage_and_copy()
    for c in mismatched:
        fix_geometry_column(conn, st, table, c, keep_z)
    if key and len(parts) > 1:
        # features on the seam between the parts appear in both files: keep one copy per key
        removed = conn.execute(sql.SQL(
            "DELETE FROM {t} WHERE ctid IN (SELECT ctid FROM (SELECT ctid, row_number() OVER "
            "(PARTITION BY {k}) AS rn FROM {t} WHERE {k} IS NOT NULL) d WHERE rn > 1)"
        ).format(t=st, k=sql.Identifier(key))).rowcount
        if removed:
            log.info("%s: removed %s duplicate rows on %s (overlap between parts)", table, f"{removed:,}", key)
        n -= removed
    for c in cols:
        if c.get("promote"):
            log.info("%s: converting %s to %s (single -> multi)", table, c["name"], c["final"])
            conn.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN {c} TYPE {} USING ST_Multi({c})").format(
                st, sql.SQL(c["final"]), c=sql.Identifier(c["name"])))
    if pk:
        conn.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY ({})").format(st, sql.Identifier(pk)))
    elif add_id:
        add_id_column(conn, st, add_id)                # numbers existing rows 1..n
    for c in cols:
        if c["kind"] == "geom":
            conn.execute(sql.SQL("CREATE INDEX ON {} USING gist ({})").format(st, sql.Identifier(c["name"])))
    log.info("%s: %s rows staged from %d file(s) (%.0fs)", table, f"{n:,}", len(parts), time.time() - t0)

    old = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(tgt)).fetchone()[0] if exists else 0
    if old and n < old * 0.5 and not force:
        raise SystemExit(f"{table}: ABORT, rows {old:,} -> {n:,} (dropped >50%); old data kept (use --force)")
    with conn.transaction():
        if exists:
            # replace the whole table (columns may have changed); dependent views must be recreated
            conn.execute(sql.SQL("DROP TABLE {}").format(tgt))
        conn.execute(sql.SQL("ALTER TABLE {} SET SCHEMA {}").format(st, sql.Identifier(schema)))
    conn.execute(sql.SQL("ANALYZE {}").format(tgt))
    log.info("%s.%s rows %s -> %s", schema, table, f"{old:,}", f"{n:,}")


# --------------------------------------------------------------------------- main
def main():
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file", default=str(Path(__file__).with_name(".env")))
    load_env_file(Path(pre.parse_known_args()[0].env_file))

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="Parquet files and/or folders (all *.parquet inside)")
    ap.add_argument("--schema", default=os.environ.get("PG_SCHEMA", "osm_india"))
    ap.add_argument("--table", "-t", action="append", default=[], metavar="NAME",
                    help="PostGIS table name. One name for several files = merge them into that one table. "
                         "Otherwise repeat once per input file (same order as the files), or use "
                         "FILE_STEM=NAME, e.g. -t villages=village_boundaries. Files given the same name "
                         "are merged. Files without a name use their file name.")
    ap.add_argument("--mode", choices=["replace", "append", "fail"], default="replace")
    ap.add_argument("--pk", help="column to make the primary key (after laundering), e.g. osm_id")
    ap.add_argument("--add-id", nargs="?", const="gid", metavar="NAME",
                    help="add an auto-numbered primary key column (default name gid) - use when the data "
                         "has no unique ID column of its own")
    ap.add_argument("--keep-z", action="store_true",
                    help="if geometries turn out to have Z (height) values the file did not declare, keep them "
                         "(default: drop Z so the table is plain 2D)")
    ap.add_argument("--dedupe", metavar="COLUMN",
                    help="when merging files, keep one row per value of this column (e.g. osm_id); "
                         "--pk implies it")
    ap.add_argument("--geom-name", default="geom", help="name for the primary geometry column (default geom)")
    ap.add_argument("--force", action="store_true", help="replace even if the row count drops by >50%%")
    ap.add_argument("--dry-run", action="store_true", help="print the planned tables, change nothing")
    ap.add_argument("--env-file", default=str(Path(__file__).with_name(".env")))
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S")

    files = []
    for i in a.inputs:
        p = Path(i)
        if p.is_dir():
            files += sorted(x for x in p.glob("*.parquet") if not x.name.startswith("."))
        elif p.is_file():
            files.append(p)
        else:
            ap.error(f"not found: {p}")
    if not files:
        ap.error("no .parquet files found")
    # resolve table names: FILE_STEM=NAME pairs, or plain names matched to the files in order
    by_stem, in_order = {}, []
    for t in a.table:
        if "=" in t:
            stem, name = t.split("=", 1)
            by_stem[stem.strip()] = name.strip()
        else:
            in_order.append(t.strip())
    if len(in_order) == 1 and len(files) > 1 and not by_stem:
        in_order = in_order * len(files)            # one name for all files -> merge into one table
    if in_order and len(in_order) != len(files):
        ap.error(f"{len(in_order)} plain --table name(s) for {len(files)} file(s); give one name (merge all), "
                 f"one per file in the same order, or use FILE_STEM=NAME")
    unknown = set(by_stem) - {f.stem for f in files}
    if unknown:
        ap.error(f"--table refers to unknown file(s): {', '.join(sorted(unknown))} "
                 f"(available: {', '.join(f.stem for f in files)})")
    names = [by_stem.get(f.stem) or (in_order[i] if in_order else f.stem) for i, f in enumerate(files)]
    tables = [launder(n) for n in names]
    for n, t in zip(names, tables):
        if n != t:
            log.warning("table name %r -> %r (lower case, letters/digits/_ only)", n, t)
    # group files by target table (several files with the same name are merged)
    groups: dict[str, list] = {}
    for f, table in zip(files, tables):
        groups.setdefault(table, []).append(f)

    plans = []
    for table, paths in groups.items():
        parts = []
        for f in paths:
            fcols, rows = plan_table(f, a.geom_name)
            parts.append((f, fcols))
            log.info("%s -> %s.%s  (%s rows)", f.name, a.schema, table, f"{rows:,}")
        cols = merge_columns(table, parts)
        names_ = [c["name"] for c in cols]
        for opt, val in (("--pk", a.pk), ("--dedupe", a.dedupe)):
            if val and val not in names_:
                ap.error(f"{table}: {opt} column {val} not found ({', '.join(names_)}). "
                         f"No unique ID in the data? use --add-id instead of --pk")
        if a.add_id and a.pk:
            ap.error("use either --pk (existing unique column) or --add-id (new numbered column), not both")
        if a.add_id and a.add_id in names_:
            ap.error(f"{table}: column {a.add_id} already exists; pick another name: --add-id my_id")
        if len(parts) > 1:
            log.info("%s: merging %d files into one table%s", table, len(parts),
                     f", one row per {a.dedupe or a.pk}" if (a.dedupe or a.pk) else
                     " (no --pk/--dedupe: rows present in both files will be kept twice)")
        for c in cols:
            src = {p.name for p, fc in parts if any(x["name"] == c["name"] for x in fc)}
            note = f"   <- {c['src']}" if c["src"] != c["name"] else ""
            if len(parts) > 1 and len(src) < len(parts):
                note += f"   (only in {', '.join(sorted(src))}; NULL for the others)"
            if c.get("promote"):
                note += "   (LineString etc. stored as Multi*)"
            log.info("      %-28s %s%s", c["name"], c.get("final", c["type"]), note)
        plans.append((table, parts, cols))

    if a.dry_run:
        log.info("dry run: nothing changed")
        return

    dsn = os.environ.get("PG_DSN", "")
    if not dsn and not os.environ.get("PGDATABASE"):
        ap.error("no database configured: fill PGDATABASE/PGUSER/PGPASSWORD in .env (or set PG_DSN)")

    import psycopg
    from psycopg import sql
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute("SELECT postgis_version()")
        except psycopg.Error:
            raise SystemExit("PostGIS is not installed in this database")
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(a.schema)))
        for table, parts, cols in plans:
            load_table(conn, table, a.schema, parts, cols, a.mode, a.pk, a.dedupe, a.force, a.add_id, a.keep_z)
    log.info("done")


if __name__ == "__main__":
    sys.exit(main())
