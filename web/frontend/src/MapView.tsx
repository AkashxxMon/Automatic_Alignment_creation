import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Map as MLMap, NavigationControl, Popup, ScaleControl, type GeoJSONSource } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import type { Feature, FeatureCollection, LineString, MultiLineString, Point } from "geojson";
import type { LonLat, RouteFeature } from "./api";
import { findBasemap } from "./basemaps";

export type DrawMode = "none" | "draw" | "pickA" | "pickB";
export type BBox = [number, number, number, number];

export interface MapAlignment {
  id: number;
  name: string;
  color: string;
  geometry: LineString | MultiLineString;
  raw?: LineString;          // the drawn polyline, shown thin and dashed under the designed curves
  highlight?: boolean;
  dim?: boolean;
}

/** One curve of an alignment, drawn as a thicker stretch; red when it is sharper than the minimum radius. */
export interface MapCurve { id: number; color: string; ok: boolean; geometry: LineString; label: string }
/** Map symbols for what is important along an alignment: [colour, label]. The glyphs are drawn in code (no image files). */
export const ICONS: Record<string, [string, string]> = {
  bridge: ["#1565c0", "Bridge over a major river"],
  bridge_minor: ["#64b5f6", "Minor bridge"],
  viaduct: ["#ef6c00", "Viaduct"],
  tunnel: ["#6a1b9a", "Tunnel / portal"],
  rob: ["#c62828", "Road over rail (ROB)"],
  rub: ["#ad1457", "Road under rail (RUB)"],
  power: ["#f9a825", "Power line crossing"],
  town: ["#455a64", "Town or city passed through"],
  protected: ["#2e7d32", "Protected area"],
};

function iconImage(kind: string): ImageData {
  const S = 64, c = document.createElement("canvas");
  c.width = c.height = S;
  const g = c.getContext("2d")!;
  const col = ICONS[kind]?.[0] ?? "#555";
  g.fillStyle = col;
  g.strokeStyle = "#fff";
  g.lineWidth = 5;
  g.lineCap = g.lineJoin = "round";
  if (kind === "rob" || kind === "rub") {                         // a rounded tag with the three letters
    g.beginPath(); g.roundRect(3, 14, 58, 36, 10); g.fill(); g.stroke();
    g.fillStyle = "#fff"; g.font = "bold 22px sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
    g.fillText(kind.toUpperCase(), 32, 33);
    return g.getImageData(0, 0, S, S);
  }
  g.beginPath(); g.arc(32, 32, 28, 0, Math.PI * 2); g.fill(); g.stroke();
  g.strokeStyle = "#fff"; g.fillStyle = "#fff"; g.lineWidth = 4.5;
  if (kind === "bridge" || kind === "bridge_minor") {              // deck and an arch under it
    g.beginPath(); g.moveTo(11, 28); g.lineTo(53, 28); g.stroke();
    g.beginPath(); g.arc(32, 28, 14, 0, Math.PI); g.stroke();
    g.beginPath(); g.moveTo(32, 28); g.lineTo(32, 42); g.stroke();
  } else if (kind === "viaduct") {                                 // deck on three piers
    g.beginPath(); g.moveTo(10, 24); g.lineTo(54, 24); g.stroke();
    for (const x of [18, 32, 46]) { g.beginPath(); g.moveTo(x, 24); g.lineTo(x, 46); g.stroke(); }
  } else if (kind === "tunnel") {                                  // a portal: arch with a dark mouth
    g.beginPath(); g.moveTo(14, 48); g.lineTo(14, 32); g.arc(32, 32, 18, Math.PI, 0); g.lineTo(50, 48); g.closePath(); g.fill();
    g.fillStyle = col; g.beginPath(); g.moveTo(23, 48); g.lineTo(23, 33); g.arc(32, 33, 9, Math.PI, 0); g.lineTo(41, 48); g.closePath(); g.fill();
  } else if (kind === "power") {                                   // a lightning bolt
    g.beginPath(); g.moveTo(36, 10); g.lineTo(21, 35); g.lineTo(31, 35); g.lineTo(27, 54); g.lineTo(44, 27); g.lineTo(33, 27); g.closePath(); g.fill();
  } else if (kind === "town") {                                    // three houses
    for (const [x, y, w] of [[10, 34, 18], [28, 26, 20], [44, 36, 12]]) {
      g.beginPath(); g.moveTo(x, y + 14); g.lineTo(x, y + 4); g.lineTo(x + w / 2, y - 6); g.lineTo(x + w, y + 4); g.lineTo(x + w, y + 14); g.closePath(); g.fill();
    }
  } else if (kind === "protected") {                               // a leaf
    g.beginPath(); g.moveTo(18, 46); g.quadraticCurveTo(14, 18, 46, 16); g.quadraticCurveTo(50, 46, 18, 46); g.fill();
    g.strokeStyle = col; g.lineWidth = 3; g.beginPath(); g.moveTo(20, 44); g.lineTo(40, 24); g.stroke();
  }
  return g.getImageData(0, 0, S, S);
}

/** A join preview: the joined line, and what was attached to what (gaps, sharp turns, junctions, the two ends). */
export interface MapPreview { geometry: LineString; marks: { coord: [number, number]; kind: "gap" | "turn" | "junction" | "a" | "b"; label: string }[] }
/** A rule violation on the map (red). */
export interface MapMark { geometry: LineString | Point; label: string }

export interface MapViewHandle {
  fitBounds: (bbox: BBox) => void;
}

interface Props {
  basemapId: string | null;
  alignments: MapAlignment[];
  showLabels: boolean;
  curves: MapCurve[];
  showCurves: boolean;
  marks: MapMark[];
  preview: MapPreview | null;
  features: RouteFeature[];
  showFeatures: boolean;
  mode: DrawMode;
  draft: LonLat[];
  a: LonLat | null;
  b: LonLat | null;
  onMapClick: (p: LonLat) => void;
  onFinishDraw: () => void;
  onAlignmentClick: (id: number) => void;
}

const EMPTY: FeatureCollection = { type: "FeatureCollection", features: [] };
const BASEMAP_ID = "basemap";
const GLYPHS = "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf";

const MapView = forwardRef<MapViewHandle, Props>(function MapView({ basemapId, alignments, showLabels, curves, showCurves, marks, preview, features, showFeatures, mode, draft, a, b, onMapClick, onFinishDraw, onAlignmentClick }, ref) {
  const box = useRef<HTMLDivElement>(null);
  const coords = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MLMap | null>(null);
  const [ready, setReady] = useState(false);
  // handlers always see the latest props without re-registering
  const live = useRef({ mode, onMapClick, onFinishDraw, onAlignmentClick });
  live.current = { mode, onMapClick, onFinishDraw, onAlignmentClick };

  useImperativeHandle(ref, () => ({
    fitBounds: (bb) => mapRef.current?.fitBounds([[bb[0], bb[1]], [bb[2], bb[3]]], { padding: 70, maxZoom: 15, duration: 600 }),
  }));

  useEffect(() => {
    if (!box.current) return;
    const map = new MLMap({ container: box.current, style: { version: 8, sources: {}, layers: [], glyphs: GLYPHS }, center: [79, 22], zoom: 4.2 });
    mapRef.current = map;
    map.addControl(new NavigationControl(), "top-right");
    map.addControl(new ScaleControl({ unit: "metric" }), "bottom-right");

    map.on("load", () => {
      for (const k of Object.keys(ICONS)) map.addImage(`ic-${k}`, iconImage(k), { pixelRatio: 2 });
      map.addSource("aligns", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "aligns-casing", type: "line", source: "aligns", layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#ffffff", "line-opacity": 0.85, "line-width": ["case", ["get", "hl"], 9, 7] } });
      map.addLayer({ id: "aligns-line", type: "line", source: "aligns", layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": ["get", "color"], "line-opacity": ["case", ["get", "dim"], 0.4, 1], "line-width": ["case", ["get", "hl"], 6, 4] } });
      map.addSource("raw", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "raw-line", type: "line", source: "raw", paint: { "line-color": ["get", "color"], "line-width": 1.5, "line-opacity": 0.8, "line-dasharray": [2, 2] } });
      map.addSource("curves", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "curves-halo", type: "line", source: "curves", layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": ["case", ["get", "ok"], "#ffffff", "#d50000"], "line-width": 11, "line-opacity": 0.95 } });
      map.addLayer({ id: "curves-core", type: "line", source: "curves", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": ["get", "color"], "line-width": 5 } });
      // tunnels, viaducts and towns passed through are drawn ON the line itself
      map.addSource("feat", { type: "geojson", data: EMPTY });
      const stretch = (icon: string): any => ["all", ["==", ["geometry-type"], "LineString"], ["==", ["get", "icon"], icon]];
      map.addLayer({ id: "feat-town", type: "line", source: "feat", filter: stretch("town"), paint: { "line-color": "#455a64", "line-width": 18, "line-opacity": 0.28 } });
      map.addLayer({ id: "feat-tunnel-case", type: "line", source: "feat", filter: stretch("tunnel"), paint: { "line-color": "#ffffff", "line-width": 11 } });
      map.addLayer({ id: "feat-tunnel", type: "line", source: "feat", filter: stretch("tunnel"), paint: { "line-color": "#4a148c", "line-width": 7, "line-dasharray": [1.2, 1.2] } });
      map.addLayer({ id: "feat-viaduct-case", type: "line", source: "feat", filter: stretch("viaduct"), paint: { "line-color": "#ffffff", "line-width": 11 } });
      map.addLayer({ id: "feat-viaduct", type: "line", source: "feat", filter: stretch("viaduct"), paint: { "line-color": "#ef6c00", "line-width": 7 } });
      map.addLayer({ id: "feat-viaduct-piers", type: "line", source: "feat", filter: stretch("viaduct"), paint: { "line-color": "#ffffff", "line-width": 7, "line-dasharray": [0.25, 1.6] } });
      map.addLayer({ id: "aligns-label", type: "symbol", source: "aligns", layout: { "symbol-placement": "line", "text-field": ["get", "name"], "text-size": 12, "text-font": ["Open Sans Semibold"], "text-offset": [0, -0.9] },
        paint: { "text-color": "#1f2d36", "text-halo-color": "#ffffff", "text-halo-width": 2 } });

      map.addSource("marks", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "marks-line", type: "line", source: "marks", filter: ["==", "$type", "LineString"], layout: { "line-cap": "round" }, paint: { "line-color": "#ff1744", "line-width": 9, "line-opacity": 0.75 } });
      map.addLayer({ id: "marks-pts", type: "circle", source: "marks", filter: ["==", "$type", "Point"], paint: { "circle-color": "#ff1744", "circle-radius": 7, "circle-stroke-color": "#fff", "circle-stroke-width": 2 } });

      map.addSource("preview", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "preview-line", type: "line", source: "preview", filter: ["==", "$type", "LineString"], layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": "#ff6d00", "line-width": 6, "line-opacity": 0.85, "line-dasharray": [2, 1] } });
      map.addLayer({ id: "preview-pts", type: "circle", source: "preview", filter: ["==", "$type", "Point"], paint: {
        "circle-radius": ["match", ["get", "kind"], ["a", "b"], 10, 7],
        "circle-color": ["match", ["get", "kind"], "gap", "#ff9800", "turn", "#8e24aa", "junction", "#212121", "a", "#2e7d32", "b", "#c62828", "#999"],
        "circle-stroke-color": "#fff", "circle-stroke-width": 2 } });
      map.addLayer({ id: "preview-ends", type: "symbol", source: "preview", filter: ["match", ["get", "kind"], ["a", "b"], true, false], layout: { "text-field": ["upcase", ["get", "kind"]], "text-size": 11, "text-font": ["Open Sans Semibold"], "text-allow-overlap": true }, paint: { "text-color": "#fff" } });

      const size: any = ["interpolate", ["linear"], ["zoom"], 5, 0.4, 10, 0.62, 14, 0.85];
      map.addLayer({ id: "feat-icons-minor", type: "symbol", source: "feat", minzoom: 9.5, filter: ["all", ["==", ["geometry-type"], "Point"], ["in", ["get", "icon"], ["literal", ["rob", "rub", "power", "bridge_minor"]]]],
        layout: { "icon-image": ["concat", "ic-", ["get", "icon"]], "icon-size": size, "icon-allow-overlap": true } });
      map.addLayer({ id: "feat-icons-major", type: "symbol", source: "feat", filter: ["all", ["==", ["geometry-type"], "Point"], ["in", ["get", "icon"], ["literal", ["bridge", "viaduct", "tunnel", "town", "protected"]]]],
        layout: { "icon-image": ["concat", "ic-", ["get", "icon"]], "icon-size": size, "icon-allow-overlap": true } });

      map.addSource("draft", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "draft-line", type: "line", source: "draft", filter: ["==", "$type", "LineString"], paint: { "line-color": "#F26419", "line-width": 3, "line-dasharray": [2, 1.5] } });
      map.addLayer({ id: "draft-pts", type: "circle", source: "draft", filter: ["==", "$type", "Point"], paint: { "circle-color": "#F26419", "circle-radius": 5, "circle-stroke-color": "#fff", "circle-stroke-width": 2 } });

      map.addSource("ab", { type: "geojson", data: EMPTY });
      map.addLayer({ id: "ab-pts", type: "circle", source: "ab", paint: { "circle-color": ["get", "color"], "circle-radius": 9, "circle-stroke-color": "#fff", "circle-stroke-width": 3 } });
      map.addLayer({ id: "ab-label", type: "symbol", source: "ab", layout: { "text-field": ["get", "label"], "text-size": 12, "text-font": ["Open Sans Semibold"], "text-allow-overlap": true },
        paint: { "text-color": "#ffffff" } });
      setReady(true);
    });

    map.on("mousemove", (e) => {
      if (coords.current) coords.current.textContent = `${e.lngLat.lat.toFixed(5)}, ${e.lngLat.lng.toFixed(5)}`;
      if (live.current.mode === "none") {
        const hit = map.getLayer("aligns-line") ? map.queryRenderedFeatures(e.point, { layers: ["aligns-line", "curves-core", "marks-line", "marks-pts"] }) : [];
        map.getCanvas().style.cursor = hit.length ? "pointer" : "";
      }
    });
    map.on("click", (e) => {
      const m = live.current.mode;
      if (m !== "none") return live.current.onMapClick([e.lngLat.lng, e.lngLat.lat]);
      const note = ["feat-icons-major", "feat-icons-minor", "preview-pts", "marks-pts", "marks-line", "curves-core"].filter((l) => map.getLayer(l));
      const info = note.length ? map.queryRenderedFeatures(e.point, { layers: note })[0] : undefined;
      if (info && info.properties?.label) {
        new Popup({ closeButton: true, maxWidth: "320px" }).setLngLat(e.lngLat).setText(String(info.properties.label)).addTo(map);
        return;
      }
      const hit = map.queryRenderedFeatures(e.point, { layers: ["aligns-line"] })[0];
      if (hit && hit.properties) live.current.onAlignmentClick(Number(hit.properties.id));
    });
    map.on("dblclick", (e) => {
      if (live.current.mode === "draw") {
        e.preventDefault();
        live.current.onFinishDraw();
      }
    });
    return () => {
      map.remove();
      mapRef.current = null;
      setReady(false);
    };
  }, []);

  // interaction mode: crosshair while plotting; double-click must not zoom while drawing
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    map.getCanvas().style.cursor = mode === "none" ? "" : "crosshair";
    if (mode === "draw") map.doubleClickZoom.disable();
    else map.doubleClickZoom.enable();
  }, [mode, ready]);

  // basemap, kept at the bottom
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    for (const id of [BASEMAP_ID + "-labels", BASEMAP_ID]) {
      if (map.getLayer(id)) map.removeLayer(id);
      if (map.getSource(id)) map.removeSource(id);
    }
    const bm = findBasemap(basemapId);
    if (!bm) return;
    map.addSource(BASEMAP_ID, { type: "raster", tiles: [bm.tiles], tileSize: 256, maxzoom: bm.maxzoom ?? 18, attribution: bm.attribution });
    const first = map.getStyle().layers.find((l) => l.id !== BASEMAP_ID && l.id !== BASEMAP_ID + "-labels")?.id;
    map.addLayer({ id: BASEMAP_ID, type: "raster", source: BASEMAP_ID }, first);
    if (bm.overlay) {                                   // labels over the imagery, still below the alignments
      map.addSource(BASEMAP_ID + "-labels", { type: "raster", tiles: [bm.overlay], tileSize: 256, maxzoom: bm.maxzoom ?? 18 });
      map.addLayer({ id: BASEMAP_ID + "-labels", type: "raster", source: BASEMAP_ID + "-labels" }, first);
    }
  }, [basemapId, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const fc: FeatureCollection = {
      type: "FeatureCollection",
      features: alignments.map((al): Feature => ({ type: "Feature", geometry: al.geometry, properties: { id: al.id, name: al.name, color: al.color, hl: !!al.highlight, dim: !!al.dim } })),
    };
    (map.getSource("aligns") as GeoJSONSource).setData(fc);
    const raw: FeatureCollection = {
      type: "FeatureCollection",
      features: alignments.filter((al) => al.raw).map((al): Feature => ({ type: "Feature", geometry: al.raw!, properties: { color: al.color } })),
    };
    (map.getSource("raw") as GeoJSONSource).setData(raw);
    map.setLayoutProperty("aligns-label", "visibility", showLabels ? "visible" : "none");
  }, [alignments, showLabels, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    (map.getSource("feat") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: showFeatures ? features.map((f): Feature => ({ type: "Feature", geometry: f.geometry, properties: { icon: f.icon, label: f.label, stretch: f.stretch } })) : [],
    });
  }, [features, showFeatures, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const fc: FeatureCollection = {
      type: "FeatureCollection",
      features: showCurves ? curves.map((c): Feature => ({ type: "Feature", geometry: c.geometry, properties: { color: c.color, ok: c.ok, label: c.label } })) : [],
    };
    (map.getSource("curves") as GeoJSONSource).setData(fc);
  }, [curves, showCurves, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const feats: Feature[] = preview
      ? [{ type: "Feature", geometry: preview.geometry, properties: {} },
         ...preview.marks.map((m): Feature => ({ type: "Feature", geometry: { type: "Point", coordinates: m.coord }, properties: { kind: m.kind, label: m.label } }))]
      : [];
    (map.getSource("preview") as GeoJSONSource).setData({ type: "FeatureCollection", features: feats });
  }, [preview, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    (map.getSource("marks") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: marks.map((m): Feature => ({ type: "Feature", geometry: m.geometry, properties: { label: m.label } })),
    });
  }, [marks, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const feats: Feature[] = draft.map((p) => ({ type: "Feature", geometry: { type: "Point", coordinates: p }, properties: {} }));
    if (draft.length >= 2) feats.push({ type: "Feature", geometry: { type: "LineString", coordinates: draft }, properties: {} });
    (map.getSource("draft") as GeoJSONSource).setData({ type: "FeatureCollection", features: feats });
  }, [draft, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const feats: Feature[] = [];
    if (a) feats.push({ type: "Feature", geometry: { type: "Point", coordinates: a }, properties: { label: "A", color: "#2e7d32" } });
    if (b) feats.push({ type: "Feature", geometry: { type: "Point", coordinates: b }, properties: { label: "B", color: "#c62828" } });
    (map.getSource("ab") as GeoJSONSource).setData({ type: "FeatureCollection", features: feats });
  }, [a, b, ready]);

  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      <div ref={box} style={{ position: "absolute", inset: 0 }} />
      <div ref={coords} className="coords" />
    </div>
  );
});

export default MapView;
