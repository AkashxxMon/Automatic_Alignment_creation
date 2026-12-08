"""Read alignment designs (horizontal geometry + finished grade line) from LandXML 1.2, e.g. the DFCC Civil 3D exports.

Data notes (see ml_from_landxml.md, Step 0):
- Coordinates in LandXML are 'northing easting'. Everything returned here is (x = easting, y = northing).
- The CRS is the file's CoordinateSystem/@epsgCode. One DFCC file has none; then a folder named like '45Z' gives UTM zone 45 N.
- Chainage = staStart + distance along the elements. It can start negative. No station equations are handled (none in the DFCC data).
- One route is split over several files whose chainages overlap by a few km; stitch_sections() joins them.

Geometry. Every element (Line, Curve, Spiral) is generated from its curvature (0, 1/R, or linear from 1/R1 to 1/R2) and then fitted exactly
onto the Start and End points in the file. The cubic-parabola spirals are drawn as clothoids: for the DFCC transitions (60-120 m, R >= 1750 m)
the difference is millimetres and the end-point fit removes it. section_qa() reports how well the elements join.
"""
from __future__ import annotations
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from pyproj import Transformer

DENSE_STEP_M = 5.0       # elements are first drawn this finely; arc chord error at R = 1750 m is ~2 mm
JOINT_TOL_M = 1.0        # sections whose chainages miss each other by less than this touch (no gap)


@dataclass
class Element:
    kind: str                     # 'line' | 'curve' | 'spiral'
    length: float
    k0: float                     # signed curvature at start (1/m); + = turning left (counter-clockwise), - = right
    k1: float                     # signed curvature at end
    start: complex                # x + iy (easting + i northing)
    end: complex
    center: complex | None = None # arcs only
    radius: float | None = None   # arcs only

    def local(self, s: np.ndarray) -> np.ndarray:
        """Points at distances s along the element in a local frame: starts at 0, heading along +x."""
        if self.kind == "line" or (self.k0 == 0.0 and self.k1 == 0.0):
            return s.astype(complex)
        if self.kind == "curve":
            k = self.k0
            return (np.exp(1j * k * s) - 1.0) / (1j * k)
        # spiral: heading th(s) = k0 s + (k1 - k0) s^2 / (2L); integrate exp(i th) finely, then pick the requested s
        n = max(2, int(math.ceil(self.length / 0.5)) + 1)
        u = np.linspace(0.0, self.length, n)
        th = self.k0 * u + (self.k1 - self.k0) * u * u / (2.0 * self.length)
        e = np.exp(1j * th)
        z = np.concatenate([[0j], np.cumsum((e[1:] + e[:-1]) * 0.5 * np.diff(u))])
        return np.interp(s, u, z.real) + 1j * np.interp(s, u, z.imag)

    def sample(self, s: np.ndarray) -> tuple[np.ndarray, float]:
        """Points at distances s along the element in map coordinates, fitted onto start/end. Also returns |fit scale - 1| * length (m):
        how far the drawn element had to be stretched to meet the file's end point (should be ~0)."""
        ends = self.local(np.array([0.0, self.length]))
        chord = ends[1] - ends[0]
        if abs(chord) < 1e-9:
            raise ValueError(f"{self.kind} element of length {self.length} has no chord")
        a = (self.end - self.start) / chord          # rotation + (ideally unit) scale
        return self.start + (self.local(s) - ends[0]) * a, abs(abs(a) - 1.0) * self.length

    def heading(self, at_end: bool) -> float:
        """Map heading (rad) at the start or the end of the element: the fit's rotation plus the local tangent angle."""
        ends = self.local(np.array([0.0, self.length]))
        rot = float(np.angle((self.end - self.start) / (ends[1] - ends[0])))
        s = self.length if at_end else 0.0
        return rot + self.k0 * s + (self.k1 - self.k0) * s * s / (2.0 * self.length)


@dataclass
class Section:
    """One Alignment element of one file: a part of a route."""
    name: str
    path: str
    package: str
    epsg: int
    epsg_source: str              # 'file' | 'folder'
    sta_start: float
    length_attr: float
    elements: list[Element]
    profile_name: str | None = None
    vertices: list[tuple[float, float, float]] = field(default_factory=list)   # (station, level, vertical-curve length; 0 = plain PVI)

    @property
    def length(self) -> float:
        return float(sum(e.length for e in self.elements))

    @property
    def sta_end(self) -> float:
        return self.sta_start + self.length

    @property
    def profile_range(self) -> tuple[float, float] | None:
        return (self.vertices[0][0], self.vertices[-1][0]) if len(self.vertices) >= 2 else None

    def dense(self, step: float = DENSE_STEP_M) -> tuple[np.ndarray, np.ndarray]:
        """(chainage, x + iy) along the whole section, every <= step m, element ends included. Cached per step."""
        cache = self.__dict__.setdefault("_dense_cache", {})
        if step not in cache:
            cache[step] = self._dense(step)
        return cache[step]

    def _dense(self, step: float) -> tuple[np.ndarray, np.ndarray]:
        chs, pts, s0 = [], [], self.sta_start
        for i, e in enumerate(self.elements):
            n = max(2, int(math.ceil(e.length / step)) + 1)
            s = np.linspace(0.0, e.length, n)
            p, _ = e.sample(s)
            if i:                                    # drop the duplicate joint point
                s, p = s[1:], p[1:]
            chs.append(s0 + s)
            pts.append(p)
            s0 += e.length
        return np.concatenate(chs), np.concatenate(pts)

    def position(self, ch: np.ndarray) -> np.ndarray:
        """x + iy at chainages ch (inside the section), by interpolation along the dense polyline."""
        c, p = self.dense()
        return np.interp(ch, c, p.real) + 1j * np.interp(ch, c, p.imag)

    def level(self, ch: np.ndarray) -> np.ndarray:
        """Finished (design) level at chainages ch: grades between PVIs, symmetric parabolas where a vertical curve is given.
        NaN outside the profile."""
        ch = np.asarray(ch, dtype=float)
        if len(self.vertices) < 2:
            return np.full(ch.shape, np.nan)
        sv = np.array([v[0] for v in self.vertices])
        zv = np.array([v[1] for v in self.vertices])
        z = np.interp(ch, sv, zv)
        g = np.diff(zv) / np.diff(sv)
        for i in range(1, len(sv) - 1):
            L = self.vertices[i][2]
            if L <= 0:
                continue
            d = L / 2.0 - np.abs(ch - sv[i])
            m = d > 0
            z[m] += (g[i] - g[i - 1]) * d[m] ** 2 / (2.0 * L)
        z[(ch < sv[0]) | (ch > sv[-1])] = np.nan
        return z


# ---------------------------------------------------------------- parsing
def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _child(el, name):
    for c in el:
        if _tag(c) == name:
            return c
    return None


def _pt(el) -> complex:
    n, e = (float(v) for v in el.text.split()[:2])   # LandXML order: northing easting
    return complex(e, n)


def _curv(radius: str | None, rot: str) -> float:
    if radius is None or radius.strip().upper() in ("INF", "INFINITY", "") or float(radius) == 0.0:
        return 0.0
    return (1.0 if rot == "ccw" else -1.0) / float(radius)


def _element(el) -> Element:
    kind = _tag(el)
    start, end = _pt(_child(el, "Start")), _pt(_child(el, "End"))
    if kind == "Line":
        return Element("line", abs(end - start) if el.get("length") is None else float(el.get("length")), 0.0, 0.0, start, end)
    rot = el.get("rot", "cw")
    if kind == "Curve":
        if el.get("crvType", "arc") != "arc":
            raise ValueError(f"unsupported Curve crvType {el.get('crvType')}")
        k = _curv(el.get("radius"), rot)
        c = _child(el, "Center")
        return Element("curve", float(el.get("length")), k, k, start, end, _pt(c) if c is not None else None, float(el.get("radius")))
    if kind == "Spiral":
        if el.get("spiType", "clothoid") not in ("clothoid", "cubicParabola"):
            raise ValueError(f"unsupported spiType {el.get('spiType')}")
        return Element("spiral", float(el.get("length")), _curv(el.get("radiusStart"), rot), _curv(el.get("radiusEnd"), rot), start, end)
    raise ValueError(f"unsupported CoordGeom element {kind}")


def _epsg_from_folder(path: Path) -> int | None:
    for part in reversed(path.parts[:-1]):
        m = re.fullmatch(r"(\d{2})\s*Z", part.strip(), re.IGNORECASE)
        if m:
            return 32600 + int(m.group(1))            # UTM north (India)
    return None


def _package(path: Path) -> str:
    for part in reversed(path.parts[:-1]):
        m = re.search(r"package[\s_-]*(\d+)", part, re.IGNORECASE)
        if m:
            return f"P{m.group(1)}"
    return path.parent.name


def read_landxml(path: str | Path) -> list[Section]:
    """All alignments of one LandXML file, each with its first profile (finished grade line)."""
    path = Path(path)
    root = ET.parse(path).getroot()
    cs = next((c for c in root if _tag(c) == "CoordinateSystem"), None)
    epsg, src = (int(cs.get("epsgCode")), "file") if cs is not None and cs.get("epsgCode") else (_epsg_from_folder(path), "folder")
    if epsg is None:
        raise ValueError(f"{path}: no CoordinateSystem/@epsgCode and no zone folder (e.g. '44Z')")
    out = []
    for al in root.iter():
        if _tag(al) != "Alignment":
            continue
        geom = _child(al, "CoordGeom")
        elems = [_element(e) for e in geom] if geom is not None else []
        sec = Section(al.get("name", path.stem), str(path), _package(path), epsg, src, float(al.get("staStart", 0.0)),
                      float(al.get("length", "nan")), elems)
        prof = _child(al, "Profile")
        pa = _child(prof, "ProfAlign") if prof is not None else None
        if pa is not None:
            sec.profile_name = pa.get("name")
            for v in pa:
                t = _tag(v)
                if t in ("PVI", "ParaCurve"):
                    s, z = (float(x) for x in v.text.split()[:2])
                    sec.vertices.append((s, z, float(v.get("length", 0.0)) if t == "ParaCurve" else 0.0))
                elif t in ("UnsymParaCurve", "CircCurve"):
                    raise ValueError(f"{path}: unsupported profile element {t}")
            sec.vertices.sort(key=lambda v: v[0])
        out.append(sec)
    return out


def read_folder(root: str | Path) -> list[Section]:
    return [s for f in sorted(Path(root).rglob("*.xml")) for s in read_landxml(f)]


# ---------------------------------------------------------------- checks
def section_qa(sec: Section) -> dict:
    """How well the file's elements fit together. Large values mean a parsing / sign error or a broken file."""
    gaps, kinks, stretch, centre = [0.0], [0.0], [0.0], [0.0]
    for a, b in zip(sec.elements, sec.elements[1:]):
        gaps.append(abs(b.start - a.end))
        d = (b.heading(False) - a.heading(True) + math.pi) % (2 * math.pi) - math.pi
        kinks.append(abs(math.degrees(d)))
    for e in sec.elements:
        stretch.append(e.sample(np.array([0.0]))[1])
        if e.kind == "curve" and e.center is not None:
            p, _ = e.sample(np.linspace(0.0, e.length, 5))
            centre.append(float(np.max(np.abs(np.abs(p - e.center) - e.radius))))
    return {"section": sec.name, "file": Path(sec.path).name, "package": sec.package, "epsg": sec.epsg, "epsg_source": sec.epsg_source,
            "sta_start": sec.sta_start, "sta_end": sec.sta_end, "elements": len(sec.elements),
            "length_diff_m": sec.length - sec.length_attr, "max_joint_gap_m": max(gaps), "max_kink_deg": max(kinks),
            "max_stretch_m": max(stretch), "max_arc_centre_err_m": max(centre),
            "profile": sec.profile_name, "profile_range": sec.profile_range}


# ---------------------------------------------------------------- stitching
@dataclass
class Route:
    """A stitched route sampled at a fixed chainage step."""
    name: str
    ch: np.ndarray
    lon: np.ndarray
    lat: np.ndarray
    x: np.ndarray                 # easting in the sample's own UTM zone
    y: np.ndarray
    epsg: np.ndarray              # per sample
    level: np.ndarray             # finished level, NaN where no profile
    section: np.ndarray           # section name per sample
    joints: list[dict]            # where the sections were cut, and how well they agreed there


def _to_wgs(epsg: int):
    return Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)


def stitch_sections(name: str, sections: list[Section], spacing: float = 20.0) -> Route:
    """Join the sections of one route by chainage. Where two sections overlap, the cut is placed in the middle of the overlap, moved
    if possible to where both have a profile; a gap is kept as a gap (no samples) and reported."""
    secs = sorted(sections, key=lambda s: s.sta_start)
    cuts, joints = [secs[0].sta_start], []
    for a, b in zip(secs, secs[1:]):
        lo, hi = b.sta_start, a.sta_end
        if hi < lo - JOINT_TOL_M:
            joints.append({"from": a.name, "to": b.name, "kind": "gap", "gap_m": lo - hi, "cut": None})
            cuts.append((hi, lo))
            continue
        pa, pb = a.profile_range, b.profile_range
        plo, phi = max(lo, pb[0] if pb else lo), min(hi, pa[1] if pa else hi)
        cut = (plo + phi) / 2.0 if phi > plo else (lo + hi) / 2.0
        pos_a, pos_b = a.position(np.array([cut]))[0], b.position(np.array([cut]))[0]
        if a.epsg != b.epsg:                          # compare in a's zone
            t = Transformer.from_crs(f"EPSG:{b.epsg}", f"EPSG:{a.epsg}", always_xy=True)
            pos_b = complex(*t.transform(pos_b.real, pos_b.imag))
        za, zb = a.level(np.array([cut]))[0], b.level(np.array([cut]))[0]
        joints.append({"from": a.name, "to": b.name, "kind": "overlap", "overlap_m": hi - lo, "cut": cut,
                       "offset_m": float(abs(pos_a - pos_b)), "level_diff_m": None if np.isnan(za) or np.isnan(zb) else float(za - zb)})
        cuts.append(cut)
    cuts.append(secs[-1].sta_end)

    parts = {k: [] for k in ("ch", "lon", "lat", "x", "y", "epsg", "level", "section")}
    for i, s in enumerate(secs):
        c0, c1 = cuts[i], cuts[i + 1]
        c0 = c0[1] if isinstance(c0, tuple) else c0
        c1 = c1[0] if isinstance(c1, tuple) else c1
        first = math.ceil(c0 / spacing) * spacing
        ch = np.arange(first, c1 + 1e-6, spacing)
        if i < len(secs) - 1 and not isinstance(cuts[i + 1], tuple):
            ch = ch[ch < c1]                          # the cut belongs to the next section
        if not len(ch):
            continue
        p = s.position(ch)
        lon, lat = _to_wgs(s.epsg).transform(p.real, p.imag)
        for k, v in (("ch", ch), ("lon", lon), ("lat", lat), ("x", p.real), ("y", p.imag), ("epsg", np.full(len(ch), s.epsg)),
                     ("level", s.level(ch)), ("section", np.full(len(ch), s.name, dtype=object))):
            parts[k].append(np.asarray(v))
    cat = {k: np.concatenate(v) for k, v in parts.items()}
    return Route(name, cat["ch"], cat["lon"], cat["lat"], cat["x"], cat["y"], cat["epsg"], cat["level"], cat["section"], joints)


def routes_by_package(sections: list[Section], spacing: float = 20.0) -> list[Route]:
    pk = {}
    for s in sections:
        pk.setdefault(s.package, []).append(s)
    return [stitch_sections(k, v, spacing) for k, v in sorted(pk.items())]
