"""MCA alignment tool: REST API (FastAPI). Serves the built frontend (web/frontend/dist) on the same port.

All state lives in the MCA database (schema mca): alignments, runs, results. Long work (scoring, route generation)
runs as background jobs that the page polls.
"""
from __future__ import annotations
import csv
import dataclasses
import io
import json
import sys
import tempfile
from pathlib import Path

WEB = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WEB.parent / "src"))

from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from shapely.geometry import LineString

from common.config import Params
from ingest.readers import vector
from mca_db import alignments as store
from mca_db import repository as repo
from mca_db.conn import connect
from mca_engine.join import JoinError, join_lines
from . import jobs

CACHE = WEB / "data" / "cache"
MAX_LINES = 10                     # alignments compared in one run
MAX_UPLOAD_MB = 50
DEM_SOURCES = ("copernicus", "srtm")

app = FastAPI(title="MCA Alignment Tool", version="0.1")


def db():
    return connect()


def _bad(msg: str, code: int = 422):
    raise HTTPException(code, msg)


# ----------------------------------------------------------------------------- models
class AlignmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    coordinates: list[list[float]]                     # [[lon, lat], ...] drawn on the map
    source: str = "drawn"


LIMIT_KEYS = ("bridge_max_major_m", "bridge_max_minor_m", "viaduct_max_m", "tunnel_max_m", "structure_straight_extra_m")   # structure limits (Limits card)
ZERO_OK = {"structure_straight_extra_m"}               # 0 switches the straight-track rule off; every other limit must be above 0


class LulcRowIn(BaseModel):
    key: str = Field(min_length=2, max_length=8)
    rule: Literal["weight", "caution", "nogo", "ignore"]
    weight: float = Field(ge=1, le=1000)


class SettingsIn(BaseModel):
    """What the Limits card saves. Every part is optional; only what is sent changes."""
    limits: dict[str, float] = {}                      # the structure limits, metres
    lulc: list[LulcRowIn] = []                         # land-use weights (mca.lulc_weight)
    forest_rule: Literal["nogo", "caution", "ignore"] | None = None   # FSI forest divisions (osm_india.forest_fsi)


class RenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class JoinIn(BaseModel):
    """Join fragments. Give EITHER alignment_ids (a few chosen lines), OR group_base (every fragment of one fragmented
    line, found by name), OR all_groups=true (every fragmented line at once)."""
    alignment_ids: list[int] = Field(default=[], max_length=2000)  # for order=listed, the order given is the order joined
    group_base: str = ""
    all_groups: bool = False
    name: str = ""                                                  # name of the result (single join only)
    order: Literal["auto", "listed"] = "auto"
    max_gap_m: float = Field(300.0, ge=0.0, le=20000.0)             # largest gap that is bridged by a straight connector
    reverse: bool = False                                           # run the result the other way
    keep_originals: bool = True                                     # the fragments are only deleted when this is false


class DeleteImportIn(BaseModel):
    """Delete the lines of ONE imported file, or (all=true with the exact confirmation text) every imported line."""
    file: str = ""
    all: bool = False
    confirm: str = ""


DELETE_ALL_PHRASE = "DELETE ALL IMPORTED"


class DeleteIn(BaseModel):
    ids: list[int] = Field(default=[], max_length=50000)
    group_base: str = ""


class RunIn(BaseModel):
    alignment_ids: list[int] = Field(min_length=1)
    overrides: dict = {}                               # engineering parameters for this run only (never saved globally)
    dem_source: str = "copernicus"
    note: str = ""


class GenerateIn(BaseModel):
    a: list[float] = Field(min_length=2, max_length=2)  # [lon, lat]
    b: list[float] = Field(min_length=2, max_length=2)
    corridor_km: float = Field(5.0, ge=1.0, le=30.0)
    n_alternatives: int = Field(3, ge=1, le=6)
    dem_source: str = "copernicus"
    overrides: dict = {}


def _check_lonlat(c, what="point"):
    if not (60 <= c[0] <= 100 and 5 <= c[1] <= 40):
        _bad(f"{what} {c} is outside India's extent (lon 60-100, lat 5-40)")


def _clean_overrides(o: dict) -> dict:
    """Only known engineering parameters, with the type of their default."""
    fields = {f.name: f for f in dataclasses.fields(Params)}
    out = {}
    for k, v in o.items():
        if k not in fields:
            _bad(f"unknown parameter '{k}'")
        default = fields[k].default
        try:
            out[k] = v if v is None else (bool(v) if isinstance(default, bool) else int(v) if isinstance(default, int) else float(v) if isinstance(default, float) else str(v))
        except (TypeError, ValueError):
            _bad(f"parameter '{k}' has an invalid value {v!r}")
    return out


# ----------------------------------------------------------------------------- cache (downloaded terrain, finished jobs)
import re

_CACHE_FILE = re.compile(r"^(dem|water)_[0-9a-f]{12}\.tif(\.part)?$")     # only files this app wrote; nothing else is ever deleted


def _cache_files() -> list[Path]:
    return [p for p in CACHE.glob("*") if p.is_file() and _CACHE_FILE.match(p.name)] if CACHE.exists() else []


@app.get("/api/cache")
def cache_info():
    """What the cache holds: downloaded terrain and water-mask files, and the jobs kept in memory."""
    files = _cache_files()
    return {"files": len(files), "size_mb": round(sum(p.stat().st_size for p in files) / 1e6, 1), "jobs": jobs.counts(),
            "partial_files": sum(p.name.endswith(".part") for p in files)}


@app.post("/api/cache/clear")
def cache_clear():
    """Delete the downloaded terrain / water-mask files (including half-finished downloads) and forget finished jobs.
    Refused while a job is running, because it may be using those files. The database (alignments, runs, results) is not touched;
    terrain is simply downloaded again the next time it is needed."""
    if jobs.counts()["running"]:
        raise HTTPException(409, "A job is running: wait for it, or stop it, and then clear the cache")
    files = _cache_files()
    freed = sum(p.stat().st_size for p in files)
    for p in files:
        p.unlink(missing_ok=True)
    return {"deleted_files": len(files), "freed_mb": round(freed / 1e6, 1), "jobs_removed": jobs.purge_finished()}


# ----------------------------------------------------------------------------- health / config
@app.get("/api/health")
def health():
    with db() as c:
        row = c.execute("SELECT current_database(), postgis_version()").fetchone()
    return {"ok": True, "database": row[0], "postgis": row[1]}


@app.get("/api/config")
def config():
    with db() as c:
        params = {k: {"value": v, "status": s, "note": n} for k, v, s, n in c.execute("SELECT key, value, status, note FROM mca.params ORDER BY key")}
        rates = {k: float(v) for k, v in c.execute("SELECT key, value FROM mca.rates ORDER BY key")}
        ht = {int(k): float(v) for k, v in c.execute("SELECT kv, cost_cr FROM mca.ht_rates ORDER BY kv")}
        roads = [{"group": g, "width_m": float(w)} for g, w in c.execute("SELECT grp, max(width_m) FROM mca.road_class WHERE charge GROUP BY grp ORDER BY max(width_m) DESC")]
        lulc = _lulc_rows(c)
        forest = c.execute("SELECT rule FROM mca.constraint_class WHERE layer_key = 'forest'").fetchone()
    return {"params": params, "rates": rates, "ht_rates": ht, "road_widths": roads, "dem_sources": list(DEM_SOURCES),
            "max_lines_per_run": MAX_LINES, "limit_keys": list(LIMIT_KEYS), "lulc": lulc, "forest_rule": forest[0] if forest else "caution"}


def _lulc_rows(c) -> list[dict]:
    from common.lulc import L1_GROUP, BU_TYPE
    out = []
    if c.execute("SELECT to_regclass('mca.lulc_weight')").fetchone()[0] is None:
        return out                                      # scripts/db_init.py has not been run yet
    for k, rule, w, st, note in c.execute("SELECT key, rule, weight, status, note FROM mca.lulc_weight ORDER BY key"):
        g = L1_GROUP.get(k[:2], k[:2])
        label = g if len(k) == 2 else (f"{g} / {BU_TYPE.get(k[2:4], k[2:4])}" if k[:2] == "BU" else f"{g} / {k[2:]}")
        out.append({"key": k, "label": label, "rule": rule, "weight": float(w), "status": st, "note": note})
    return out


@app.put("/api/settings")
def save_settings(body: SettingsIn):
    """Save structure length limits, land-use weights and the forest rule. Takes effect on the next run / generation."""
    for k, v in body.limits.items():
        if k not in LIMIT_KEYS:
            _bad(f"unknown limit '{k}'")
        if not ((0 <= v if k in ZERO_OK else 0 < v) and v <= 1_000_000):
            _bad(f"limit '{k}' must be {'0 or more' if k in ZERO_OK else 'above 0'} and at most 1,000,000 m")
    for row in body.lulc:
        if len(row.key) not in (2, 4, 8) or not row.key.isalnum():
            _bad(f"land-use key '{row.key}' must be 2, 4 or 8 letters/digits")
    with db() as c:
        for k, v in body.limits.items():
            c.execute("INSERT INTO mca.params(key, value, status) VALUES (%s, to_jsonb(%s::float8), 'confirmed') "
                      "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, status = 'confirmed'", (k, v))
        for row in body.lulc:
            c.execute("INSERT INTO mca.lulc_weight(key, rule, weight, status) VALUES (%s, %s, %s, 'confirmed') "
                      "ON CONFLICT (key) DO UPDATE SET rule = EXCLUDED.rule, weight = EXCLUDED.weight, status = 'confirmed'",
                      (row.key.upper(), row.rule, row.weight))
        if body.forest_rule:
            c.execute("UPDATE mca.constraint_class SET rule = %s WHERE layer_key = 'forest'", (body.forest_rule,))
        c.commit()
    return config()


# ----------------------------------------------------------------------------- alignments
@app.get("/api/alignments")
def list_alignments():
    with db() as c:
        return store.list_all(c)


@app.post("/api/alignments", status_code=201)
def create_alignment(body: AlignmentIn):
    if body.source not in ("drawn", "generated", "imported"):
        _bad("source must be drawn, imported or generated")
    if len(body.coordinates) < 2 or any(len(p) < 2 for p in body.coordinates):
        _bad("an alignment needs at least two [lon, lat] points")
    for p in body.coordinates:
        _check_lonlat(p, "vertex")
    line = LineString([(p[0], p[1]) for p in body.coordinates])
    if line.length * 111000 < 100:
        _bad("the alignment is shorter than 100 m")
    with db() as c:
        return store.add(c, body.name.strip(), body.source, line)


@app.post("/api/alignments/import", status_code=201)
async def import_alignments(files: list[UploadFile] = File(...), join: bool = Form(False), max_gap_m: float = Form(300.0)):
    """Import line files. With join=true, the lines of each file are joined into ONE alignment (fragments of a line)."""
    created, skipped = [], []
    with db() as c, tempfile.TemporaryDirectory() as d:
        for f in files:
            suffix = Path(f.filename or "").suffix.lower()
            if suffix not in vector.SUFFIXES:
                skipped.append({"file": f.filename, "reason": f"unsupported type '{suffix}' (use {', '.join(vector.SUFFIXES)})"})
                continue
            data = await f.read()
            if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
                skipped.append({"file": f.filename, "reason": f"larger than {MAX_UPLOAD_MB} MB"})
                continue
            path = Path(d) / f"upload{len(created) + len(skipped)}{suffix}"
            path.write_bytes(data)
            try:
                lines = vector.read_alignments(path)
            except (ValueError, RuntimeError, json.JSONDecodeError) as e:
                skipped.append({"file": f.filename, "reason": str(e)})
                continue
            if not lines:
                skipped.append({"file": f.filename, "reason": "no line features found"})
            if join and len(lines) > 1:
                frag_names = [n for n, _ in lines]
                try:
                    joined, rep = join_lines([l for _, l in lines], frag_names, order="auto", max_gap_m=max_gap_m)
                except JoinError as e:
                    skipped.append({"file": f.filename, "reason": f"not joined: {e}"})
                    continue
                lines = [(Path(f.filename or "joined").stem, joined)]
                join_meta = {"joined_from": frag_names, "gaps": rep["gaps"], "bridged_m": rep["bridged_m"]}
            else:
                join_meta = {}
            for name, line in lines:
                try:
                    _check_lonlat(line.coords[0], "start")
                    _check_lonlat(line.coords[-1], "end")
                except HTTPException as e:
                    skipped.append({"file": f.filename, "reason": f"{name}: {e.detail}"})
                    continue
                created.append(store.add(c, name, "imported", line, {"file": f.filename, **join_meta}))
    return {"created": created, "skipped": skipped}


@app.get("/api/alignments/summary")
def alignments_summary(q: str = "", limit: int = 200, offset: int = 0):
    """Alignments without geometry, paged and filtered by name. Fragments of fragmented lines are left out (see /groups)."""
    with db() as c:
        return store.summary(c, q, max(1, min(limit, 1000)), max(0, offset))


@app.get("/api/alignments/groups")
def alignments_groups():
    """Fragmented lines (several pieces with the same name before a trailing _number)."""
    with db() as c:
        return store.groups(c)


@app.get("/api/alignments/geometry")
def alignments_geometry(ids: str = "", base: str = ""):
    """Geometry on demand: ?ids=1,2,3 (up to 500 lines) or ?base=NAME (all fragments of a group as one MultiLineString)."""
    with db() as c:
        if base:
            g = store.group_geometry(c, base)
            if g is None:
                _bad("no such group", 404)
            return g
        try:
            want = [int(x) for x in ids.split(",") if x.strip()]
        except ValueError:
            _bad("ids must be a comma-separated list of numbers")
        if not 0 < len(want) <= 500:
            _bad("give between 1 and 500 ids")
        return store.geometries(c, want)


@app.get("/api/imports")
def list_imports():
    """Imported layers: one per imported file, with the number of lines and total length."""
    with db() as c:
        return store.imports(c)


@app.post("/api/imports/delete")
def delete_imports(body: DeleteImportIn):
    """Delete an imported layer (all lines created by one file) in one step. Only imported lines are deleted: joined, drawn and
    generated alignments and saved run results are kept. `all` needs confirm == "DELETE ALL IMPORTED"."""
    if body.all:
        if body.confirm != DELETE_ALL_PHRASE:
            _bad(f'to delete every imported layer send confirm="{DELETE_ALL_PHRASE}"')
        with db() as c:
            ids = store.delete_imports(c, None)
        return {"deleted": len(ids), "ids": ids}
    if not body.file:
        _bad("give the file name of the imported layer (see GET /api/imports), or all=true with the confirmation")
    with db() as c:
        if not any(i["file"] == body.file for i in store.imports(c)):
            _bad("no imported layer with that file name", 404)
        ids = store.delete_imports(c, body.file)
    return {"deleted": len(ids), "ids": ids}


@app.get("/api/alignments/design")
def alignments_design(ids: str, speed: float | None = None):
    """The designed alignment for display: smooth curves for a few-IP line, measured curves for a digitised line, each with its
    radius and whether it meets the minimum radius for the design speed (`speed`, km/h; default: the configured one)."""
    from mca_engine.design import design_alignment
    try:
        want = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        _bad("ids must be a comma-separated list of numbers")
    if not 0 < len(want) <= 20:
        _bad("give between 1 and 20 ids")
    ov = _clean_overrides({"design_speed_kmph": speed} if speed else {})
    out = []
    with db() as c:
        p = repo.load_params(c, **ov)
        for i in want:
            a = store.get(c, i)
            if a is None:
                _bad(f"alignment {i} does not exist", 404)
            out.append({"id": i, "name": a["name"], **design_alignment(LineString(a["geometry"]["coordinates"]), p)})
    return out


def _join_one(c, lines, names, body: JoinIn, result_name: str, meta_extra: dict):
    line, rep = join_lines(lines, names, order=body.order, max_gap_m=body.max_gap_m, reverse=body.reverse)
    meta = {"joined_from": names[:20], "fragments": rep["fragments"], "gaps": rep["gaps"][:50], "bridged_m": rep["bridged_m"],
            "mode": body.order, **meta_extra}
    return store.add(c, result_name, "joined", line, meta), rep


@app.post("/api/alignments/join/preview")
def join_preview(body: JoinIn):
    """Work out a join WITHOUT saving it: the joined line and what was attached to what (touching joints, bridged gaps, sharp
    turns, junctions, the two ends). Same body as /join, for one group or a few chosen lines."""
    if body.all_groups:
        _bad("preview one line at a time: choose a fragmented line, or tick the lines to join")
    with db() as c:
        if body.group_base:
            frags = store.group_lines(c, body.group_base)
            if len(frags) < 2:
                _bad("fewer than two fragments with that name")
            lines, names, name = [l for _, _, l in frags], [n for _, n, _ in frags], body.name.strip() or body.group_base
        else:
            ids = list(dict.fromkeys(body.alignment_ids))
            if len(ids) < 2:
                _bad("choose at least two different alignments")
            found = [store.get(c, i) for i in ids]
            if any(f is None for f in found):
                _bad("an alignment id does not exist", 404)
            lines, names = [LineString(f["geometry"]["coordinates"]) for f in found], [f["name"] for f in found]
            name = body.name.strip() or f"{names[0]} + {len(names) - 1} joined"
    try:
        line, rep = join_lines(lines, names, order=body.order, max_gap_m=body.max_gap_m, reverse=body.reverse)
    except JoinError as e:
        _bad(str(e))
    from shapely.geometry import mapping
    return {"name": name, "geometry": mapping(line), "report": rep, "length_km": round(rep["length_m"] / 1000.0, 3)}


@app.post("/api/alignments/join", status_code=201)
def join_alignments(body: JoinIn):
    """Attach fragments into new alignment(s). `order=auto` finds the order and direction; `listed` follows the ids as given.
    A group (or all groups) is joined fragment-by-fragment by their ends; a group that does not form one chain is reported
    in `failed` and left unchanged. Joining ALL groups never deletes the fragments in the same call."""
    if body.all_groups and not body.keep_originals:
        _bad("joining all groups cannot delete the fragments in the same step: join first, then delete the fragments of "
             "each group on its own (POST /api/alignments/delete)")
    joined, failed = [], []
    with db() as c:
        if body.all_groups or body.group_base:
            bases = [g["base"] for g in store.groups(c)] if body.all_groups else [body.group_base]
            for base in bases:
                if body.all_groups and store.already_joined(c, base):
                    failed.append({"name": base, "reason": "already joined (use that line's own Join button to make another copy)"})
                    continue
                frags = store.group_lines(c, base)
                if len(frags) < 2:
                    failed.append({"name": base, "reason": "fewer than two fragments with that name"})
                    continue
                name = body.name.strip() if (body.name.strip() and not body.all_groups) else base
                if store.name_taken(c, name):
                    k = 2
                    while store.name_taken(c, f"{name} ({k})"):
                        k += 1
                    name = f"{name} ({k})"
                try:
                    new, rep = _join_one(c, [l for _, _, l in frags], [n for _, n, _ in frags], body, name, {"group": base})
                except JoinError as e:
                    failed.append({"name": base, "reason": str(e)})
                    continue
                if not body.keep_originals:
                    store.delete_many(c, [i for i, _, _ in frags])
                joined.append({"alignment": new, "report": {k: v for k, v in rep.items() if k != "order"}})
            if not joined:
                _bad("; ".join(f"{f['name']}: {f['reason']}" for f in failed) or "nothing to join")
        else:
            ids = list(dict.fromkeys(body.alignment_ids))
            if len(ids) < 2:
                _bad("choose at least two different alignments")
            found = [store.get(c, i) for i in ids]
            if any(f is None for f in found):
                _bad("an alignment id does not exist", 404)
            lines = [LineString(f["geometry"]["coordinates"]) for f in found]
            names = [f["name"] for f in found]
            name = body.name.strip() or f"{names[0]} + {len(names) - 1} joined"
            try:
                new, rep = _join_one(c, lines, names, body, name, {"joined_ids": ids[:50]})
            except JoinError as e:
                _bad(str(e))
            if not body.keep_originals:
                store.delete_many(c, ids)
            joined.append({"alignment": new, "report": rep})
    return {"joined": joined, "failed": failed, "originals_deleted": not body.keep_originals}


@app.post("/api/alignments/delete")
def alignments_delete(body: DeleteIn):
    """Delete many alignments: the given ids, or every fragment of ONE group. Saved run results are kept."""
    if not body.ids and not body.group_base:
        _bad("give ids or group_base")
    with db() as c:
        ids = list(body.ids)
        if body.group_base:
            ids += [i for i, _, _ in store.group_lines(c, body.group_base)]
        return {"deleted": store.delete_many(c, ids)}


@app.patch("/api/alignments/{alignment_id}")
def rename_alignment(alignment_id: int, body: RenameIn):
    with db() as c:
        r = store.rename(c, alignment_id, body.name.strip())
    if r is None:
        _bad("no such alignment", 404)
    return r


@app.delete("/api/alignments/{alignment_id}", status_code=204)
def delete_alignment(alignment_id: int):
    with db() as c:
        if not store.delete(c, alignment_id):
            _bad("no such alignment", 404)


@app.post("/api/points/import")
async def import_points(file: UploadFile = File(...)):
    """Two points (or the two ends of a line) from a file, for route generation."""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in vector.SUFFIXES:
        _bad(f"unsupported type '{suffix}'")
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / f"points{suffix}"
        path.write_bytes(await file.read())
        try:
            pts = vector.read_points(path)
        except (ValueError, RuntimeError, json.JSONDecodeError) as e:
            _bad(str(e))
    for _, lon, lat in pts:
        _check_lonlat([lon, lat])
    return {"points": [{"name": n, "lon": lo, "lat": la} for n, lo, la in pts]}


# ----------------------------------------------------------------------------- jobs
@app.get("/api/jobs/{job_id}")
def job_state(job_id: str):
    j = jobs.get(job_id)
    if j is None:
        _bad("no such job", 404)
    return j


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str):
    if jobs.get(job_id) is None:
        _bad("no such job", 404)
    return {"stopping": jobs.cancel(job_id)}


@app.post("/api/generate", status_code=202)
def generate_alignments(body: GenerateIn):
    """Route generation from two points. The job's result lists the alignments it saved."""
    from mca_engine import generate as gen
    _check_lonlat(body.a, "A")
    _check_lonlat(body.b, "B")
    if body.dem_source not in DEM_SOURCES:
        _bad(f"dem_source must be one of {DEM_SOURCES}")
    ov = _clean_overrides(body.overrides)

    def work(progress, cancelled):
        with db() as c:
            alts = gen.generate(c, tuple(body.a), tuple(body.b), corridor_km=body.corridor_km, n_alt=body.n_alternatives,
                                dem_source=body.dem_source, cache_dir=CACHE, overrides=ov, progress=progress, cancelled=cancelled)
            saved = [store.add(c, a["name"], "generated", a["line"], a["meta"]) for a in alts]
        return {"alignments": saved}

    return {"job_id": jobs.start("generate", work)}


@app.post("/api/runs", status_code=202)
def start_run(body: RunIn):
    """Score and rank the chosen alignments. The job's result is the run (also stored in the database)."""
    from mca_engine import runner
    if not 1 <= len(body.alignment_ids) <= MAX_LINES:
        _bad(f"choose between 1 and {MAX_LINES} alignments")
    if body.dem_source not in DEM_SOURCES:
        _bad(f"dem_source must be one of {DEM_SOURCES}")
    ov = _clean_overrides(body.overrides)
    with db() as c:
        found = [store.get(c, i) for i in dict.fromkeys(body.alignment_ids)]
    if any(f is None for f in found):
        _bad("an alignment id does not exist", 404)
    lines, seen = {}, {}
    for f in found:                                    # names must be unique inside a run
        n = f["name"]
        seen[n] = seen.get(n, 0) + 1
        lines[n if seen[n] == 1 else f"{n} ({seen[n]})"] = LineString(f["geometry"]["coordinates"])

    def work(progress, cancelled):
        with db() as c:
            return runner.run_alignments(c, lines, overrides=ov, dem_source=body.dem_source, note=body.note,
                                         cache_dir=CACHE, progress=progress, cancelled=cancelled)

    return {"job_id": jobs.start("run", work)}


# ----------------------------------------------------------------------------- runs
def _run_payload(c, run_id: int) -> dict | None:
    r = c.execute("SELECT run_id, created_at, note, dem, summary FROM mca.runs WHERE run_id=%s", (run_id,)).fetchone()
    if r is None:
        return None
    rows = c.execute("SELECT l.name, lr.rank, lr.detail, ST_AsGeoJSON(l.geom) FROM mca.line_results lr "
                     "JOIN mca.manual_lines l USING (line_id) WHERE lr.run_id=%s ORDER BY lr.rank NULLS LAST, lr.total_cr", (run_id,)).fetchall()
    return {"run_id": r[0], "created_at": r[1].isoformat(), "note": r[2], "summary": r[4],
            "lines": [{"name": n, "rank": rk, "geometry": json.loads(g), **(d or {})} for n, rk, d, g in rows]}


@app.get("/api/runs")
def list_runs():
    with db() as c:
        rows = c.execute("SELECT r.run_id, r.created_at, r.note, count(lr.line_id), min(lr.total_cr) FILTER (WHERE lr.compliant) "
                         "FROM mca.runs r LEFT JOIN mca.line_results lr USING (run_id) GROUP BY r.run_id ORDER BY r.run_id DESC LIMIT 100").fetchall()
    return [{"run_id": a, "created_at": b.isoformat(), "note": n, "lines": k, "best_cr": best} for a, b, n, k, best in rows]


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    with db() as c:
        p = _run_payload(c, run_id)
    if p is None:
        _bad("no such run", 404)
    return p


@app.delete("/api/runs/{run_id}", status_code=204)
def delete_run(run_id: int):
    with db() as c:
        n = c.execute("DELETE FROM mca.runs WHERE run_id=%s", (run_id,)).rowcount
        c.commit()
    if not n:
        _bad("no such run", 404)


@app.get("/api/runs/{run_id}/export.csv")
def export_csv(run_id: int):
    with db() as c:
        p = _run_payload(c, run_id)
    if p is None:
        _bad("no such run", 404)
    keys = sorted({k for l in p["lines"] for k in l.get("cost", {})})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["rank", "cost_order", "name", "length_km", "total_cr", "compliant", "violations", *[f"cost_{k}_cr" for k in keys]])
    for l in p["lines"]:
        w.writerow([l["rank"] or "", l.get("cost_rank", ""), l["name"], round(l["length_m"] / 1000, 3), round(l["total_cr"], 2), l["compliant"],
                    "; ".join(sorted({v["kind"] for v in l["violations"]})), *[round(l["cost"].get(k, 0.0), 2) for k in keys]])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="mca_run_{run_id}.csv"'})


@app.get("/api/runs/{run_id}/export.geojson")
def export_geojson(run_id: int):
    with db() as c:
        p = _run_payload(c, run_id)
    if p is None:
        _bad("no such run", 404)
    feats = [{"type": "Feature", "geometry": l["geometry"],
              "properties": {"name": l["name"], "rank": l["rank"], "cost_order": l.get("cost_rank"), "total_cr": l["total_cr"], "length_m": l["length_m"],
                             "compliant": l["compliant"], **{f"cost_{k}": v for k, v in l["cost"].items()}}} for l in p["lines"]]
    return Response(json.dumps({"type": "FeatureCollection", "features": feats}), media_type="application/geo+json",
                    headers={"Content-Disposition": f'attachment; filename="mca_run_{run_id}.geojson"'})


# ----------------------------------------------------------------------------- frontend
_DIST = WEB / "frontend" / "dist"
if _DIST.exists():
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="frontend")
