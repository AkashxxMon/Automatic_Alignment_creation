"""Alignments created in the UI (table mca.alignments)."""
from __future__ import annotations
import json
import shapely
from shapely.geometry import LineString


def _row(r):
    return {"id": r[0], "name": r[1], "source": r[2], "geometry": json.loads(r[3]), "meta": r[4],
            "length_km": round(float(r[5]) / 1000.0, 3), "created_at": r[6].isoformat()}


_SEL = ("SELECT alignment_id, name, source, ST_AsGeoJSON(geom), meta, ST_Length(geom::geography), created_at "
        "FROM mca.alignments")


def list_all(conn) -> list[dict]:
    return [_row(r) for r in conn.execute(_SEL + " ORDER BY alignment_id")]


def get(conn, alignment_id: int) -> dict | None:
    r = conn.execute(_SEL + " WHERE alignment_id=%s", (alignment_id,)).fetchone()
    return _row(r) if r else None


def add(conn, name: str, source: str, line: LineString, meta: dict | None = None) -> dict:
    line = shapely.force_2d(line)
    new_id = conn.execute("INSERT INTO mca.alignments(name, source, geom, meta) VALUES (%s,%s,ST_SetSRID(ST_GeomFromWKB(%s),4326),%s::jsonb) "
                          "RETURNING alignment_id", (name, source, shapely.to_wkb(line), json.dumps(meta or {}))).fetchone()[0]
    conn.commit()
    return get(conn, new_id)


def rename(conn, alignment_id: int, name: str) -> dict | None:
    conn.execute("UPDATE mca.alignments SET name=%s WHERE alignment_id=%s", (name, alignment_id))
    conn.commit()
    return get(conn, alignment_id)


def delete(conn, alignment_id: int) -> bool:
    n = conn.execute("DELETE FROM mca.alignments WHERE alignment_id=%s", (alignment_id,)).rowcount
    conn.commit()
    return n > 0


# ----------------------------------------------------------------------------- fragments (many lines of one alignment)
# A fragment is an alignment whose name ends in "_<digits>" (as the KMZ files name their pieces); the fragments of one
# alignment share the name before that suffix (the "base"). Only bases with two or more fragments count as fragmented.
BASE = r"regexp_replace(name, '_[0-9]+$', '')"
IS_FRAG = r"name ~ '_[0-9]+$'"
_FRAG_CTE = f"""WITH a AS (SELECT alignment_id, name, source, created_at, meta, geom, {IS_FRAG} AS frag, {BASE} AS base FROM mca.alignments),
 g AS (SELECT base, count(*) AS n FROM a WHERE frag GROUP BY base HAVING count(*) >= 2)"""


def summary(conn, q: str = "", limit: int = 200, offset: int = 0) -> dict:
    """Alignments WITHOUT geometry, fragments of fragmented lines left out (see groups()). Paged, filtered by name."""
    like = f"%{q.strip()}%"
    where = "WHERE NOT (a.frag AND a.base IN (SELECT base FROM g)) AND a.name ILIKE %s"
    total = conn.execute(f"{_FRAG_CTE} SELECT count(*) FROM a {where}", (like,)).fetchone()[0]
    rows = conn.execute(f"{_FRAG_CTE} SELECT alignment_id, name, source, ST_Length(geom::geography), ST_NPoints(geom), meta, created_at "
                        f"FROM a {where} ORDER BY alignment_id LIMIT %s OFFSET %s", (like, limit, offset)).fetchall()
    return {"total": total, "items": [{"id": r[0], "name": r[1], "source": r[2], "length_km": round(float(r[3]) / 1000.0, 3), "n_points": r[4],
                                       "meta": r[5], "created_at": r[6].isoformat()} for r in rows]}


def groups(conn) -> list[dict]:
    """Fragmented lines: one entry per base name with how many fragments and their total length."""
    rows = conn.execute(f"{_FRAG_CTE} SELECT a.base, count(*), sum(ST_Length(a.geom::geography)), min(a.alignment_id), "
                        f"max(a.source) FROM a JOIN g USING (base) WHERE a.frag GROUP BY a.base ORDER BY sum(ST_Length(a.geom::geography)) DESC").fetchall()
    return [{"base": b, "count": n, "length_km": round(float(L) / 1000.0, 1), "first_id": i, "source": s} for b, n, L, i, s in rows]


def geometries(conn, ids: list[int]) -> list[dict]:
    rows = conn.execute("SELECT alignment_id, name, ST_AsGeoJSON(geom) FROM mca.alignments WHERE alignment_id = ANY(%s)", (ids,)).fetchall()
    return [{"id": i, "name": n, "geometry": json.loads(g)} for i, n, g in rows]


def group_geometry(conn, base: str) -> dict | None:
    """All fragments of a base as ONE MultiLineString (for a quick preview on the map)."""
    r = conn.execute(f"SELECT ST_AsGeoJSON(ST_Collect(geom)), count(*) FROM mca.alignments WHERE {IS_FRAG} AND {BASE} = %s", (base,)).fetchone()
    return {"geometry": json.loads(r[0]), "count": r[1]} if r and r[1] else None


def group_lines(conn, base: str):
    """[(id, name, LineString lon/lat)] of a base's fragments, in id order."""
    rows = conn.execute(f"SELECT alignment_id, name, ST_AsBinary(geom) FROM mca.alignments WHERE {IS_FRAG} AND {BASE} = %s ORDER BY alignment_id", (base,)).fetchall()
    return [(i, n, shapely.from_wkb(bytes(g))) for i, n, g in rows]


def name_taken(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM mca.alignments WHERE name = %s", (name,)).fetchone() is not None


def delete_many(conn, ids: list[int]) -> int:
    n = conn.execute("DELETE FROM mca.alignments WHERE alignment_id = ANY(%s)", (ids,)).rowcount
    conn.commit()
    return n


# ----------------------------------------------------------------------------- imported layers (one per imported file)
NO_FILE = "(no file recorded)"
_FILE = f"coalesce(meta->>'file', '{NO_FILE}')"


def imports(conn) -> list[dict]:
    """Imported layers: one entry per source file, with how many lines it created. Joined / drawn / generated lines are not imports."""
    rows = conn.execute(f"SELECT {_FILE} AS f, count(*), sum(ST_Length(geom::geography)), min(created_at), "
                        f"count(*) FILTER (WHERE {IS_FRAG}) FROM mca.alignments WHERE source = 'imported' "
                        f"GROUP BY 1 ORDER BY min(created_at)").fetchall()
    return [{"file": f, "count": n, "length_km": round(float(L) / 1000.0, 1), "imported_at": t.isoformat(), "fragments": fr}
            for f, n, L, t, fr in rows]


def delete_imports(conn, file: str | None) -> list[int]:
    """Delete the lines imported from one file (file=None: every imported line). Returns the deleted ids. Only source='imported'
    rows are ever touched, so joined, drawn and generated alignments (and saved run results) stay."""
    if file is None:
        rows = conn.execute("DELETE FROM mca.alignments WHERE source = 'imported' RETURNING alignment_id").fetchall()
    else:
        rows = conn.execute(f"DELETE FROM mca.alignments WHERE source = 'imported' AND {_FILE} = %s RETURNING alignment_id", (file,)).fetchall()
    conn.commit()
    return [r[0] for r in rows]


def already_joined(conn, base: str) -> bool:
    """True if a joined alignment was already made from this group of fragments."""
    return conn.execute("SELECT 1 FROM mca.alignments WHERE source = 'joined' AND meta->>'group' = %s LIMIT 1", (base,)).fetchone() is not None
