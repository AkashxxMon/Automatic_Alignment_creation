import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { LineString, MultiLineString } from "geojson";
import MapView, { ICONS, type BBox, type DrawMode, type MapAlignment, type MapCurve, type MapMark, type MapPreview, type MapViewHandle } from "./MapView";
import Resizer from "./Resizer";
import Header, { P, labelStyle } from "./Header";
import ProgressBar from "./ProgressBar";
import SettingsCard from "./SettingsCard";
import { CostBars, ProfileChart } from "./charts";
import { fmtCr, fmtKm } from "./format";
import { BASEMAPS } from "./basemaps";
import {
  JobStopped, cancelJob, clearCache, createAlignment, deleteAlignment, deleteAllImportLayers, deleteBulk, deleteImportLayer, deleteRun, getCache, listImports, exportUrl, getConfig, getDesign, getGeometries, getGroupGeometry, getHealth, getRun,
  importAlignments, importPoints, joinAlignments, listGroups, previewJoin, listRuns, listSummary, renameAlignment, startGenerate, startRun, waitForJob,
  type Alignment, type AlignmentSummary, type RouteFeature, type AppConfig, type CacheInfo, type DesignInfo, type GroupInfo, type ImportLayer, type JoinPreview, type JoinBody, type LineResult, type LonLat, type RunListItem, type RunPayload,
} from "./api";

const MIN_SIDEBAR = 300;
const MAX_SIDEBAR = 720;
const PAGE = 100;
const PALETTE = ["#e91e63", "#00acc1", "#ff9800", "#7e57c2", "#43a047", "#f44336", "#3f51b5", "#009688", "#8d6e63", "#c0ca33"];
const IMPORT_TYPES = ".geojson,.json,.kml,.kmz,.zip,.shp,.gpkg,.gml";

type Geo = { coordinates: number[] | number[][] | number[][][] };
const flat = (c: number[] | number[][] | number[][][]): number[][] =>
  typeof c[0] === "number" ? [c as number[]] : Array.isArray((c as number[][])[0]?.[0]) ? (c as number[][][]).flat() : (c as number[][]);
const boundsOf = (al: { geometry: Geo }[]): BBox | null => {
  let w = 180, s = 90, e = -180, n = -90;
  for (const a of al) for (const [x, y] of flat(a.geometry.coordinates)) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  return w > e ? null : [w, s, e, n];
};
const closeTo = (p: LonLat, q: LonLat) => Math.abs(p[0] - q[0]) < 1e-5 && Math.abs(p[1] - q[1]) < 1e-5;
const num = (s: string) => (s.trim() === "" ? NaN : Number(s));
const msgOf = (e: unknown) => (e instanceof Error ? e.message : String(e));
const summaryOf = (a: Alignment): AlignmentSummary => ({ id: a.id, name: a.name, source: a.source, length_km: a.length_km, n_points: a.geometry.coordinates.length, meta: a.meta, created_at: a.created_at });

interface JobUi { fraction: number; message: string; jobId: string | null; stopping: boolean }

export default function App() {
  const mapRef = useRef<MapViewHandle>(null);
  const [theme, setTheme] = useState<"light" | "dark">(() => (document.documentElement.dataset.theme === "dark" ? "dark" : "light"));
  const [sidebarWidth, setSidebarWidth] = useState(410);
  const [health, setHealth] = useState<string | null>(null);
  const [cfg, setCfg] = useState<AppConfig | null>(null);
  const [fatal, setFatal] = useState<string | null>(null);

  // alignments: a paged list without geometry, fragmented lines as groups, geometry fetched only for what is shown
  const [items, setItems] = useState<AlignmentSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [limit, setLimit] = useState(PAGE);
  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");
  const [groups, setGroups] = useState<GroupInfo[]>([]);
  const [imports, setImports] = useState<ImportLayer[]>([]);
  const [cache, setCache] = useState<CacheInfo | null>(null);
  const [cacheMsg, setCacheMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [known, setKnown] = useState<Record<number, AlignmentSummary>>({});
  const [geoms, setGeoms] = useState<Record<number, LineString>>({});
  const [shownGroups, setShownGroups] = useState<Record<string, MultiLineString>>({});
  const [designs, setDesigns] = useState<Record<number, DesignInfo>>({});
  const [showCurves, setShowCurves] = useState(true);
  const [showFeatures, setShowFeatures] = useState(true);
  const [selected, setSelected] = useState<number[]>([]);
  const [mode, setMode] = useState<DrawMode>("none");
  const [draft, setDraft] = useState<LonLat[]>([]);
  const [drawName, setDrawName] = useState("");
  const [alMsg, setAlMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [alBusy, setAlBusy] = useState<string | null>(null);

  // joining fragments
  const [gap, setGap] = useState("300");
  const [joinOnImport, setJoinOnImport] = useState(false);
  const [deleteFrags, setDeleteFrags] = useState(false);
  const [joinOpen, setJoinOpen] = useState(false);
  const [joinName, setJoinName] = useState("");
  const [joinOrder, setJoinOrder] = useState<"auto" | "listed">("auto");
  const [joinReverse, setJoinReverse] = useState(false);
  const [joinKeep, setJoinKeep] = useState(true);
  const [preview, setPreview] = useState<{ title: string; body: JoinBody; data: JoinPreview } | null>(null);

  // generation
  const [pa, setPa] = useState<LonLat | null>(null);
  const [pb, setPb] = useState<LonLat | null>(null);
  const [aText, setAText] = useState({ lon: "", lat: "" });
  const [bText, setBText] = useState({ lon: "", lat: "" });
  const [nAlt, setNAlt] = useState(3);
  const [corridor, setCorridor] = useState(5);
  const [gen, setGen] = useState<JobUi | null>(null);
  const [genErr, setGenErr] = useState<string | null>(null);

  // ranking
  const [speed, setSpeed] = useState("120");
  const [gradeN, setGradeN] = useState("200");
  const [maxFill, setMaxFill] = useState("12");
  const [maxCut, setMaxCut] = useState("25");
  const [tracks, setTracks] = useState("1");
  const [demSource, setDemSource] = useState("copernicus");
  const [note, setNote] = useState("");
  const [run, setRun] = useState<JobUi | null>(null);
  const [runErr, setRunErr] = useState<string | null>(null);
  const [result, setResult] = useState<RunPayload | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const [nameToId, setNameToId] = useState<Record<string, number>>({});
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [pendingRun, setPendingRun] = useState<number | null>(null);

  // map options
  const [basemapId, setBasemapId] = useState<string | null>("osm");
  const [showLabels, setShowLabels] = useState(true);

  const colorOf = useCallback((id: number) => { const i = selected.indexOf(id); return i >= 0 ? PALETTE[i % PALETTE.length] : "#7a8a96"; }, [selected]);
  const remember = useCallback((list: AlignmentSummary[]) => setKnown((k) => ({ ...k, ...Object.fromEntries(list.map((a) => [a.id, a])) })), []);
  const maxLines = cfg?.max_lines_per_run ?? 10;
  const isPlaceholder = (k: string) => cfg?.params[k]?.status === "placeholder";
  const gapM = num(gap);

  // ------------------------------------------------------------------ start-up and refresh
  const reload = useCallback(async () => {
    const [s, g, r, im, ca] = await Promise.all([listSummary(query, limit), listGroups(), listRuns(), listImports(), getCache()]);
    setItems(s.items);
    setTotal(s.total);
    setGroups(g);
    setImports(im);
    setCache(ca);
    setRuns(r);
    remember(s.items);
  }, [query, limit, remember]);

  useEffect(() => {
    (async () => {
      try {
        const h = await getHealth();
        setHealth(`${h.database} · PostGIS ${h.postgis.split(" ")[0]}`);
        const c = await getConfig();
        setCfg(c);
        const v = (k: string) => c.params[k]?.value;
        if (typeof v("design_speed_kmph") === "number") setSpeed(String(v("design_speed_kmph")));
        if (typeof v("ruling_gradient") === "number") setGradeN(String(Math.round(1 / (v("ruling_gradient") as number))));
        if (typeof v("max_fill_m") === "number") setMaxFill(String(v("max_fill_m")));
        if (typeof v("max_cut_m") === "number") setMaxCut(String(v("max_cut_m")));
        if (typeof v("track_factor") === "number") setTracks(String(v("track_factor")));
        const deep = Number(new URLSearchParams(window.location.search).get("run"));   // ?run=ID opens a saved run
        if (deep > 0) setPendingRun(deep);
      } catch (e) {
        setFatal(msgOf(e));
      }
    })();
  }, []);

  useEffect(() => { reload().catch((e) => setFatal(msgOf(e))); }, [reload]);
  useEffect(() => { const t = window.setTimeout(() => { setQuery(queryInput); setLimit(PAGE); }, 300); return () => window.clearTimeout(t); }, [queryInput]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme === "dark" ? "dark" : "";
    try { localStorage.setItem("mca-theme", theme); } catch { /* private mode */ }
  }, [theme]);

  // geometry of the ticked alignments, loaded when needed
  useEffect(() => {
    const need = selected.filter((id) => !geoms[id]);
    if (!need.length) return;
    let alive = true;
    getGeometries(need).then((r) => { if (alive) setGeoms((g) => ({ ...g, ...Object.fromEntries(r.map((x) => [x.id, x.geometry])) })); }).catch((e) => setAlMsg({ kind: "err", text: msgOf(e) }));
    return () => { alive = false; };
  }, [selected, geoms]);

  // the designed alignment (curves) of the ticked lines; the design speed decides which curves are too sharp
  const speedNum = num(speed);
  useEffect(() => {
    const ids = selected.slice(0, 20);
    if (!ids.length) { setDesigns({}); return; }
    let alive = true;
    const t = window.setTimeout(() => {
      getDesign(ids, Number.isFinite(speedNum) && speedNum > 0 ? speedNum : undefined)
        .then((r) => { if (alive) setDesigns(Object.fromEntries(r.map((d) => [d.id, d]))); })
        .catch((e) => { if (alive) setAlMsg({ kind: "err", text: `Curves: ${msgOf(e)}` }); });
    }, 400);
    return () => { alive = false; window.clearTimeout(t); };
  }, [selected, speedNum]);

  // ------------------------------------------------------------------ drawing
  const startDraw = () => { setMode("draw"); setDraft([]); setDrawName(`Alignment ${total + 1}`); setAlMsg(null); };
  const cancelDraw = useCallback(() => { setMode("none"); setDraft([]); }, []);
  const finishDraw = useCallback(async () => {
    const pts = draft.filter((p, i) => i === 0 || !closeTo(p, draft[i - 1]));
    if (pts.length < 2) { setAlMsg({ kind: "err", text: "Click at least two points on the map." }); return; }
    try {
      const created = await createAlignment(drawName.trim() || `Alignment ${total + 1}`, pts, "drawn");
      remember([summaryOf(created)]);
      setGeoms((g) => ({ ...g, [created.id]: created.geometry }));
      await reload();
      setSelected((s) => (s.length < maxLines ? [...s, created.id] : s));
      setMode("none");
      setDraft([]);
      setAlMsg({ kind: "ok", text: `Saved "${created.name}" (${created.length_km} km).` });
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    }
  }, [draft, drawName, total, maxLines, reload, remember]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA") return;
      if (mode === "draw") {
        if (e.key === "Enter") finishDraw();
        else if (e.key === "Escape") cancelDraw();
        else if (e.key === "Backspace") { e.preventDefault(); setDraft((d) => d.slice(0, -1)); }
      } else if ((mode === "pickA" || mode === "pickB") && e.key === "Escape") setMode("none");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mode, finishDraw, cancelDraw]);

  const onMapClick = (p: LonLat) => {
    if (mode === "draw") setDraft((d) => [...d, p]);
    else if (mode === "pickA") { setPa(p); setAText({ lon: p[0].toFixed(5), lat: p[1].toFixed(5) }); setMode("none"); }
    else if (mode === "pickB") { setPb(p); setBText({ lon: p[0].toFixed(5), lat: p[1].toFixed(5) }); setMode("none"); }
  };

  const toggle = (id: number) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : s.length < maxLines ? [...s, id] : (setAlMsg({ kind: "err", text: `At most ${maxLines} alignments can be compared in one run.` }), s)));

  // new alignments (imported, joined, generated) are remembered, drawn and ticked
  const adopt = (made: Alignment[], fit = true) => {
    remember(made.map(summaryOf));
    setGeoms((g) => ({ ...g, ...Object.fromEntries(made.map((a) => [a.id, a.geometry])) }));
    setSelected((s) => [...new Set([...s, ...made.map((a) => a.id)])].slice(0, maxLines));
    const bb = boundsOf(made);
    if (fit && bb) mapRef.current?.fitBounds(bb);
  };

  const onImport = async (files: FileList | null) => {
    if (!files || !files.length) return;
    if (joinOnImport && !(gapM >= 0)) { setAlMsg({ kind: "err", text: "Enter the largest gap (metres) to bridge." }); return; }
    setAlBusy("Importing…");
    try {
      const r = await importAlignments([...files], joinOnImport ? { join: true, maxGap: gapM } : undefined);
      await reload();
      adopt(r.created.slice(0, maxLines));
      const skipped = r.skipped.map((x) => `${x.file}: ${x.reason}`).join(" · ");
      setAlMsg({ kind: r.created.length ? "ok" : "err", text: `Imported ${r.created.length} alignment(s).${skipped ? " Skipped: " + skipped : ""}` });
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    } finally {
      setAlBusy(null);
    }
  };

  const onRename = async (a: AlignmentSummary) => {
    const n = window.prompt("Alignment name", a.name);
    if (n && n.trim() && n.trim() !== a.name) { await renameAlignment(a.id, n.trim()); await reload(); remember([{ ...a, name: n.trim() }]); }
  };
  const onDelete = async (a: AlignmentSummary) => {
    if (!window.confirm(`Delete "${a.name}"? Results already saved from earlier runs are kept.`)) return;
    await deleteAlignment(a.id);
    setSelected((s) => s.filter((x) => x !== a.id));
    await reload();
  };

  // ------------------------------------------------------------------ joining fragments
  const afterJoin = async (r: Awaited<ReturnType<typeof joinAlignments>>) => {
    await reload();
    adopt(r.joined.map((j) => j.alignment).slice(0, maxLines));
    const km = r.joined.reduce((s, j) => s + j.report.length_m, 0) / 1000;
    const bridged = r.joined.reduce((s, j) => s + j.report.bridged_m, 0);
    const failed = r.failed.map((f) => `${f.name}: ${f.reason}`).join(" · ");
    setAlMsg({
      kind: failed && !r.joined.length ? "err" : "ok",
      text: `Joined ${r.joined.length} alignment(s), ${km.toFixed(1)} km${bridged ? `, ${bridged.toFixed(0)} m of gaps bridged` : ", no gaps"}.${r.originals_deleted ? " Fragments removed." : ""}${failed ? " Not joined: " + failed : ""}`,
    });
  };
  const runJoin = async (label: string, body: JoinBody) => {
    setAlBusy(label);
    setAlMsg(null);
    try {
      await afterJoin(await joinAlignments(body));
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    } finally {
      setAlBusy(null);
    }
  };
  const gapOk = gapM >= 0 && gapM <= 20000;
  const onJoinSelected = async () => {
    await runJoin("Joining…", { alignment_ids: selected, name: joinName, order: joinOrder, max_gap_m: gapM, reverse: joinReverse, keep_originals: joinKeep });
    setJoinOpen(false);
    setJoinName("");
    if (!joinKeep) setSelected((s) => s.filter((id) => !selected.includes(id)));
  };
  const onJoinGroup = async (g: GroupInfo) => {
    if (deleteFrags && !window.confirm(`Join the ${g.count.toLocaleString()} fragments of "${g.base}" and then DELETE those fragments?`)) return;
    await runJoin(`Joining ${g.base}…`, { group_base: g.base, max_gap_m: gapM, keep_originals: !deleteFrags });
    setShownGroups(({ [g.base]: _gone, ...rest }) => rest);
  };
  // preview: work the join out without saving it, draw it, and say what was attached to what
  const showPreview = async (title: string, body: JoinBody) => {
    setAlBusy("Working out the join…");
    setAlMsg(null);
    try {
      const data = await previewJoin(body);
      setPreview({ title, body, data });
      const bb = boundsOf([{ geometry: data.geometry }]);
      if (bb) mapRef.current?.fitBounds(bb);
    } catch (e) {
      setPreview(null);
      setAlMsg({ kind: "err", text: msgOf(e) });
    } finally {
      setAlBusy(null);
    }
  };
  const onPreviewGroup = (g: GroupInfo) => showPreview(g.base, { group_base: g.base, max_gap_m: gapM, keep_originals: !deleteFrags });
  const onPreviewSelected = () => showPreview(joinName.trim() || `${known[selected[0]]?.name ?? "selected"} + ${selected.length - 1}`,
    { alignment_ids: selected, name: joinName, order: joinOrder, max_gap_m: gapM, reverse: joinReverse, keep_originals: joinKeep });
  const onConfirmPreview = async () => {
    if (!preview) return;
    const b = preview.body;
    if (!b.keep_originals && !window.confirm(`Join "${preview.title}" and then DELETE the pieces it was made from?`)) return;
    setPreview(null);
    await runJoin("Joining…", b);
    if (b.alignment_ids) { setJoinOpen(false); setJoinName(""); if (!b.keep_originals) setSelected((s) => s.filter((id) => !b.alignment_ids!.includes(id))); }
    const gb = b.group_base;
    if (gb) setShownGroups(({ [gb]: _gone, ...rest }) => rest);
  };
  const previewForMap: MapPreview | null = useMemo(() => {
    if (!preview) return null;
    const r = preview.data.report;
    const marks: MapPreview["marks"] = [
      { coord: r.ends.a, kind: "a", label: "End A of the joined line" },
      { coord: r.ends.b, kind: "b", label: "End B of the joined line" },
      ...r.gaps.map((g) => ({ coord: g.at, kind: "gap" as const, label: `Bridged gap of ${g.gap_m} m between "${g.between[0]}" and "${g.between[1]}" (turn ${g.turn_deg}°)` })),
      ...r.sharp_turns.map((g) => ({ coord: g.at, kind: "turn" as const, label: `Sharp joint: the line turns ${g.turn_deg}° between "${g.between[0]}" and "${g.between[1]}"` })),
      ...r.junctions.map((j) => ({ coord: j.at, kind: "junction" as const, label: `${j.pieces} pieces meet here; the straightest continuation was used` })),
    ];
    return { geometry: preview.data.geometry, marks };
  }, [preview]);
  const onJoinAll = () => runJoin(`Joining ${groups.length} lines…`, { all_groups: true, max_gap_m: gapM, keep_originals: true });
  const onShowGroup = async (g: GroupInfo) => {
    if (shownGroups[g.base]) { setShownGroups(({ [g.base]: _gone, ...rest }) => rest); return; }
    try {
      const r = await getGroupGeometry(g.base);
      setShownGroups((s) => ({ ...s, [g.base]: r.geometry }));
      const bb = boundsOf([{ geometry: r.geometry }]);
      if (bb) mapRef.current?.fitBounds(bb);
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    }
  };
  const onDeleteGroup = async (g: GroupInfo) => {
    if (!window.confirm(`Delete the ${g.count.toLocaleString()} fragments of "${g.base}"? Alignments already joined from them, and saved results, are kept.`)) return;
    setAlBusy("Deleting…");
    try {
      const r = await deleteBulk({ group_base: g.base });
      setShownGroups(({ [g.base]: _gone, ...rest }) => rest);
      await reload();
      setAlMsg({ kind: "ok", text: `Deleted ${r.deleted.toLocaleString()} fragments of "${g.base}".` });
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    } finally {
      setAlBusy(null);
    }
  };
  const totalFrags = groups.reduce((s, g) => s + g.count, 0);

  // the lines of a deleted import are forgotten by the page too
  const forgetIds = (ids: number[]) => {
    const gone = new Set(ids);
    setSelected((s) => s.filter((id) => !gone.has(id)));
    setKnown((k) => Object.fromEntries(Object.entries(k).filter(([id]) => !gone.has(Number(id)))));
    setGeoms((g) => Object.fromEntries(Object.entries(g).filter(([id]) => !gone.has(Number(id)))));
    setShownGroups({});
  };
  const onDeleteImport = async (l: ImportLayer) => {
    if (!window.confirm(`Delete the imported layer "${l.file}"?\n\n${l.count.toLocaleString()} lines (${l.length_km.toLocaleString()} km) imported from it will be removed.\nLines you joined, drew or generated, and saved results, are kept.`)) return;
    setAlBusy("Deleting imported layer…");
    try {
      const r = await deleteImportLayer(l.file);
      forgetIds(r.ids);
      await reload();
      setAlMsg({ kind: "ok", text: `Deleted the imported layer "${l.file}": ${r.deleted.toLocaleString()} lines.` });
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    } finally {
      setAlBusy(null);
    }
  };
  const onDeleteAllImports = async () => {
    const n = imports.reduce((a, l) => a + l.count, 0);
    if (!window.confirm(`Delete ALL ${imports.length} imported layer(s), ${n.toLocaleString()} lines in total?\n\nLines you joined, drew or generated, and saved results, are kept.`)) return;
    if (window.prompt('Type DELETE to confirm') !== "DELETE") return;
    setAlBusy("Deleting imported layers…");
    try {
      const r = await deleteAllImportLayers();
      forgetIds(r.ids);
      await reload();
      setAlMsg({ kind: "ok", text: `Deleted all imported layers: ${r.deleted.toLocaleString()} lines.` });
    } catch (e) {
      setAlMsg({ kind: "err", text: msgOf(e) });
    } finally {
      setAlBusy(null);
    }
  };
  const onClearCache = async () => {
    if (!window.confirm("Clear the cache? Downloaded terrain and water files, unfinished downloads and finished-job records are deleted. Your alignments and results are not touched; terrain is downloaded again when needed.")) return;
    setCacheMsg(null);
    try {
      const r = await clearCache();
      setCacheMsg({ kind: "ok", text: `Cleared ${r.deleted_files} file(s), ${r.freed_mb} MB freed${r.jobs_removed ? `; ${r.jobs_removed} finished job record(s) removed` : ""}.` });
      setCache(await getCache());
    } catch (e) {
      setCacheMsg({ kind: "err", text: msgOf(e) });
    }
  };

  // ------------------------------------------------------------------ generation
  const syncPoint = (which: "a" | "b", t: { lon: string; lat: string }) => {
    const lon = num(t.lon), lat = num(t.lat);
    const p: LonLat | null = Number.isFinite(lon) && Number.isFinite(lat) ? [lon, lat] : null;
    if (which === "a") { setAText(t); setPa(p); } else { setBText(t); setPb(p); }
  };
  const onImportPoints = async (files: FileList | null) => {
    if (!files || !files[0]) return;
    try {
      const { points } = await importPoints(files[0]);
      const [p1, p2] = points;
      setPa([p1.lon, p1.lat]); setAText({ lon: p1.lon.toFixed(5), lat: p1.lat.toFixed(5) });
      setPb([p2.lon, p2.lat]); setBText({ lon: p2.lon.toFixed(5), lat: p2.lat.toFixed(5) });
      mapRef.current?.fitBounds([Math.min(p1.lon, p2.lon), Math.min(p1.lat, p2.lat), Math.max(p1.lon, p2.lon), Math.max(p1.lat, p2.lat)]);
      setGenErr(null);
    } catch (e) {
      setGenErr(msgOf(e));
    }
  };
  const overrides = () => ({
    design_speed_kmph: num(speed), ruling_gradient: 1 / num(gradeN), max_fill_m: num(maxFill), max_cut_m: num(maxCut), track_factor: num(tracks),
  });
  const settingsOk = [speed, gradeN, maxFill, maxCut, tracks].every((s) => Number.isFinite(num(s)) && num(s) > 0);

  const onGenerate = async () => {
    if (!pa || !pb) return;
    setGenErr(null);
    setGen({ fraction: 0, message: "Starting", jobId: null, stopping: false });
    try {
      const { job_id } = await startGenerate({ a: pa, b: pb, corridor_km: corridor, n_alternatives: nAlt, dem_source: demSource, overrides: overrides() });
      setGen((g) => g && { ...g, jobId: job_id });
      const r = await waitForJob<{ alignments: Alignment[] }>(job_id, (fraction, message) => setGen((g) => g && { ...g, fraction, message }));
      await reload();
      getCache().then(setCache).catch(() => {});
      adopt(r.alignments);
      const m = r.alignments[0]?.meta as Record<string, unknown> | undefined;
      const widened = m?.widened ? ` The search was widened from ±${m.corridor_km} to ±${m.corridor_used_km} km (on a coarser grid) to find a way over ground instead of long bridges, tunnels or water; the routes were then refined in a ±${m.band_km ?? 4} km band.${m.heaviest_ground ? ` Heaviest ground used: ${m.heaviest_ground}.` : ""}` : "";
      setAlMsg({ kind: "ok", text: `Generated ${r.alignments.length} option(s), cheapest first; each next one costs a little more.${widened} They are ticked; press Rank for the full comparison.` });
    } catch (e) {
      if (!(e instanceof JobStopped)) setGenErr(msgOf(e));
    } finally {
      setGen(null);
    }
  };

  // ------------------------------------------------------------------ ranking
  const picked = selected.map((id) => known[id]).filter((a): a is AlignmentSummary => !!a);
  const onRank = async () => {
    if (!picked.length) return;
    setRunErr(null);
    setRun({ fraction: 0, message: "Starting", jobId: null, stopping: false });
    try {
      const { job_id } = await startRun({ alignment_ids: picked.map((a) => a.id), overrides: overrides(), dem_source: demSource, note });
      setRun((g) => g && { ...g, jobId: job_id });
      const r = await waitForJob<RunPayload>(job_id, (fraction, message) => setRun((g) => g && { ...g, fraction, message }));
      setResult(r);
      setNameToId(Object.fromEntries(picked.map((a) => [a.name, a.id])));
      setActive(r.lines.find((l) => l.rank === 1)?.name ?? r.lines[0]?.name ?? null);
      setRuns(await listRuns());
      getCache().then(setCache).catch(() => {});
      const bb = boundsOf(selected.filter((id) => geoms[id]).map((id) => ({ geometry: geoms[id] })));
      if (bb) mapRef.current?.fitBounds(bb);
    } catch (e) {
      if (!(e instanceof JobStopped)) setRunErr(msgOf(e));
    } finally {
      setRun(null);
    }
  };
  const onStop = async (j: JobUi | null, set: (f: (x: JobUi | null) => JobUi | null) => void) => {
    if (!j?.jobId) return;
    set((x) => x && { ...x, stopping: true });
    try { await cancelJob(j.jobId); } catch { /* the job may have just finished */ }
  };
  const loadRun = useCallback(async (id: number) => {
    try {
      const r = await getRun(id);
      setResult(r);
      const found: Record<string, number> = {};                        // alignments that still exist are ticked and highlightable
      for (const l of r.lines) {
        const hit = Object.values(known).find((a) => a.name === l.name) ?? (await listSummary(l.name, 20)).items.find((a) => a.name === l.name);
        if (hit) { found[l.name] = hit.id; remember([hit]); }
      }
      setNameToId(found);
      setSelected(Object.values(found));
      setActive(r.lines.find((l) => l.rank === 1)?.name ?? r.lines[0]?.name ?? null);
      const bb = boundsOf(r.lines.filter((l) => l.geometry).map((l) => ({ geometry: l.geometry! })));
      if (bb) mapRef.current?.fitBounds(bb);
    } catch (e) {
      setRunErr(msgOf(e));
    }
  }, [known, remember]);
  useEffect(() => {
    if (pendingRun === null) return;
    const id = pendingRun;
    setPendingRun(null);
    loadRun(id);
  }, [pendingRun, loadRun]);
  const onDeleteRun = async () => {
    if (!result?.run_id || !window.confirm(`Delete saved run ${result.run_id}?`)) return;
    await deleteRun(result.run_id);
    setResult(null);
    setActive(null);
    setRuns(await listRuns());
  };

  // ------------------------------------------------------------------ map data
  const mapAlignments: MapAlignment[] = useMemo(() => {
    const out: MapAlignment[] = [];
    for (const id of selected) {
      const k = known[id], g = geoms[id], d = designs[id];
      if (k && g) out.push({ id, name: k.name, color: colorOf(id), geometry: d?.geometry ?? g, raw: d?.mode === "fitted" ? g : undefined, highlight: !!result && active !== null && nameToId[active] === id });
    }
    Object.entries(shownGroups).forEach(([base, g], i) => out.push({ id: -1000 - i, name: `${base} (fragments)`, color: "#7a8a96", geometry: g, dim: true }));
    if (result) {                                              // saved runs whose alignments no longer exist are drawn from the stored geometry
      const have = new Set(out.map((o) => o.name));
      result.lines.forEach((l, i) => {
        if (l.geometry && !have.has(l.name)) out.push({ id: -(i + 1), name: l.name, color: "#7a8a96", geometry: l.geometry, highlight: active === l.name });
      });
    }
    return out;
  }, [selected, known, geoms, designs, shownGroups, result, active, nameToId, colorOf]);

  const mapCurves: MapCurve[] = useMemo(() => selected.flatMap((id) => (designs[id]?.curves ?? []).filter((c) => c.geometry).map((c): MapCurve => ({
    id, color: colorOf(id), ok: c.ok, geometry: c.geometry!,
    label: `${known[id]?.name ?? ""} · curve ${c.n + 1}: radius ${c.R ? Math.round(c.R).toLocaleString() : "?"} m, turns ${Number.isFinite(c.deflection) ? c.deflection.toFixed(1) : "?"}°${c.length_m ? `, ${Math.round(c.length_m)} m long` : ""}. ${c.ok ? `Meets the minimum radius (${Math.round(designs[id].r_min)} m).` : `BELOW the minimum radius of ${Math.round(designs[id].r_min)} m for this design speed.`}`,
  }))), [selected, designs, known, colorOf]);

  const activeLine: LineResult | null = result?.lines.find((l) => l.name === active) ?? null;
  const best = result?.summary.ranked[0]?.total_cr ?? null;
  const activeId = active !== null ? nameToId[active] : undefined;
  const marks: MapMark[] = useMemo(() => (activeLine?.violations ?? []).filter((v) => v.geometry).map((v) => ({ geometry: v.geometry!, label: `${v.kind.replace(/_/g, " ")}: ${v.detail}` })), [activeLine]);
  const colorByName = (name: string) => (nameToId[name] !== undefined ? colorOf(nameToId[name]) : "#7a8a96");
  const busy = gen !== null || run !== null || alBusy !== null;

  if (fatal) {
    return (
      <div style={{ padding: 40, maxWidth: 640 }}>
        <h3>The backend is not reachable</h3>
        <div className="err">{fatal}</div>
        <p className="muted">Start it with <code>web/run_backend.sh</code> and check that the database connection (<code>service=mca</code>) works.</p>
      </div>
    );
  }

  return (
    <div className="app">
      <header className="app-header">
        <div className="brand">
          <img className="logo" src="/logo.svg" alt="" />
          <div>
            <h3>MCA</h3>
            <div className="tagline">Railway alignment tool: compare, rank and generate alignments by cost</div>
          </div>
        </div>
        <div className="header-right">
          <div className="chip" title="Database connection"><span className={`dot ${health ? "ok" : "bad"}`} />{health ?? "connecting…"}</div>
          <button className="on-dark" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>{theme === "dark" ? "Light" : "Dark"}</button>
        </div>
      </header>

      <div className="app-body">
        <div className="map-wrap">
          <MapView ref={mapRef} basemapId={basemapId} alignments={mapAlignments} showLabels={showLabels} curves={mapCurves} showCurves={showCurves} marks={marks} preview={previewForMap} features={activeLine?.features ?? []} showFeatures={showFeatures} mode={mode} draft={draft} a={pa} b={pb}
            onMapClick={onMapClick} onFinishDraw={finishDraw} onAlignmentClick={(id) => id > 0 && toggle(id)} />
        </div>

        <aside className="sidebar" style={{ width: sidebarWidth }}>
          {/* ------------------------------------------------------------ 1 alignments */}
          <section className="card c-data">
            <div className="card-head">
              <Header title="1 · Alignments" info={<>
                <P>The alignments you want to compare. Add them by <strong>drawing</strong> on the map or by <strong>importing</strong> a file (GeoJSON, KML/KMZ, zipped Shapefile, GeoPackage, GML). Alignments made in card 2 appear here too.</P>
                <P>Tick up to {maxLines} to compare. Click a line on the map to tick or untick it. Only ticked lines are loaded onto the map.</P>
                <P><strong>Fragmented lines.</strong> A line that was drawn in many pieces (named like <em>Name_1, Name_2, …</em>) is shown as one entry under <em>Fragmented lines</em>, not as thousands of rows. <em>Join</em> attaches the pieces by their ends into one alignment, whatever their order or direction. Gaps up to the limit are bridged by a straight connector and reported; if the pieces do not form one chain nothing is joined and the nearest gap is shown, so you can raise the limit or fix the data.</P>
                <P>To attach a few chosen lines instead, tick them and use <em>Join selected</em>: in order of the ticks, or automatically.</P>
              </>} />
            </div>
            <div className="row">
              <button className={mode === "draw" ? "on" : "primary"} onClick={() => (mode === "draw" ? cancelDraw() : startDraw())} disabled={busy}>
                {mode === "draw" ? "Cancel drawing" : "Draw on map"}
              </button>
              <input type="file" accept={IMPORT_TYPES} multiple style={{ display: "none" }} id="imp-al" onChange={(e) => { onImport(e.target.files); e.target.value = ""; }} />
              <button onClick={() => document.getElementById("imp-al")?.click()} disabled={busy || mode === "draw"}>Import file</button>
              <span className="grow" />
              <button className="mini" onClick={() => setSelected(items.slice(0, maxLines).map((a) => a.id))} disabled={!items.length}>All</button>
              <button className="mini" onClick={() => setSelected([])} disabled={!selected.length}>None</button>
            </div>
            <label className="muted" title="The lines inside each imported file are attached into one alignment">
              <input type="checkbox" checked={joinOnImport} onChange={(e) => setJoinOnImport(e.target.checked)} /> Join the lines of each file into one alignment on import
            </label>
            {mode === "draw" && (
              <div className="inner" style={{ margin: "8px 0" }}>
                <div className="row">
                  <span style={labelStyle}>Name</span>
                  <input type="text" className="grow" value={drawName} onChange={(e) => setDrawName(e.target.value)} />
                </div>
                <div className="muted">Click the map to add vertices ({draft.length} so far). Double-click or Enter to finish, Backspace to undo, Esc to cancel.</div>
                <div className="row">
                  <button className="primary" onClick={finishDraw} disabled={draft.length < 2}>Finish and save</button>
                  <button onClick={() => setDraft((d) => d.slice(0, -1))} disabled={!draft.length}>Undo point</button>
                </div>
              </div>
            )}
            {alBusy && <div className="note">{alBusy}</div>}
            {preview && <JoinPreviewPanel p={preview} onJoin={onConfirmPreview} onClear={() => setPreview(null)} busy={busy} />}
            {alMsg && <div className={alMsg.kind === "ok" ? "note" : "err"}>{alMsg.text}</div>}

            {groups.length > 0 && (
              <div className="grp">
                <Header level="sub" title={`Fragmented lines · ${groups.length} line${groups.length === 1 ? "" : "s"} in ${totalFrags.toLocaleString()} pieces`}
                  info={<P>Pieces of one line, found by their names (<em>Name_1, Name_2, …</em>). <strong>Show</strong> draws all pieces of a line on the map. <strong>Join</strong> attaches them into one alignment; the pieces are kept unless you tick the delete box. <strong>Delete</strong> removes the pieces of one line.</P>} />
                <div className="row">
                  <span className="muted">Largest gap to bridge (m)</span>
                  <input type="text" className="num" value={gap} onChange={(e) => setGap(e.target.value)} disabled={busy} style={{ width: 64 }} />
                  <span className="grow" />
                  <button className="primary go" onClick={onJoinAll} disabled={busy || !gapOk} title="Join every fragmented line below; the pieces are kept">Join all {groups.length}</button>
                </div>
                <label className="muted" title="After joining ONE line, delete its pieces. Not available with Join all."><input type="checkbox" checked={deleteFrags} onChange={(e) => setDeleteFrags(e.target.checked)} /> Delete the pieces after joining a line</label>
                <div style={{ marginTop: 4 }}>
                  {groups.map((g) => (
                    <div className="grp-row" key={g.base}>
                      <div className="al-name" title={g.base} style={{ flex: 1 }}>{g.base}<div className="al-sub">{g.count.toLocaleString()} pieces · {g.length_km.toLocaleString()} km</div></div>
                      <button className={`mini ${shownGroups[g.base] ? "on" : ""}`} onClick={() => onShowGroup(g)} disabled={busy}>{shownGroups[g.base] ? "Hide" : "Show"}</button>
                      <button className="mini" onClick={() => onPreviewGroup(g)} disabled={busy || !gapOk} title="Show how the pieces attach, without saving">Preview</button>
                      <button className="mini primary" onClick={() => onJoinGroup(g)} disabled={busy || !gapOk}>Join</button>
                      <button className="plain" title="Delete the pieces" onClick={() => onDeleteGroup(g)} disabled={busy}>✕</button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {imports.length > 0 && (
              <div className="grp">
                <Header level="sub" title={`Imported layers · ${imports.length} file${imports.length === 1 ? "" : "s"}`}
                  info={<P>One entry per imported file. <strong>Delete layer</strong> removes every line that file created, in one step, so you do not have to delete pieces one by one. Lines you <em>joined</em>, drew or generated, and saved results, are not touched.</P>} />
                {imports.map((l) => (
                  <div className="grp-row" key={l.file}>
                    <div className="al-name" title={l.file} style={{ flex: 1 }}>{l.file}<div className="al-sub">{l.count.toLocaleString()} lines · {l.length_km.toLocaleString()} km{l.fragments ? ` · ${l.fragments.toLocaleString()} pieces` : ""}</div></div>
                    <button className="mini danger" onClick={() => onDeleteImport(l)} disabled={busy} title="Delete every line imported from this file">Delete layer</button>
                  </div>
                ))}
                {imports.length > 1 && (
                  <div className="row"><span className="grow" /><button className="mini danger" onClick={onDeleteAllImports} disabled={busy}>Delete all imported layers</button></div>
                )}
              </div>
            )}

            <div className="row" style={{ marginTop: 10 }}>
              <input type="text" className="grow" placeholder="Filter alignments by name…" value={queryInput} onChange={(e) => setQueryInput(e.target.value)} />
              <button className="mini" onClick={() => setJoinOpen((o) => !o)} disabled={busy || selected.length < 2} title="Attach the ticked lines into one alignment">Join selected ({selected.length})</button>
            </div>
            {joinOpen && selected.length >= 2 && (
              <div className="inner" style={{ margin: "8px 0" }}>
                <div className="row"><span style={labelStyle}>Name</span><input type="text" className="grow" placeholder={`${known[selected[0]]?.name ?? ""} + ${selected.length - 1} joined`} value={joinName} onChange={(e) => setJoinName(e.target.value)} /></div>
                <div className="row">
                  <span style={labelStyle}>Order</span>
                  <select value={joinOrder} onChange={(e) => setJoinOrder(e.target.value as "auto" | "listed")}>
                    <option value="auto">Automatic (by nearest ends)</option>
                    <option value="listed">In the order I ticked them</option>
                  </select>
                </div>
                <div className="row"><span style={labelStyle}>Largest gap (m)</span><input type="text" className="num" value={gap} onChange={(e) => setGap(e.target.value)} style={{ width: 64 }} /></div>
                <label className="muted"><input type="checkbox" checked={joinReverse} onChange={(e) => setJoinReverse(e.target.checked)} /> Run the result the other way</label><br />
                <label className="muted"><input type="checkbox" checked={joinKeep} onChange={(e) => setJoinKeep(e.target.checked)} /> Keep the original lines</label>
                <div className="row"><button onClick={onPreviewSelected} disabled={busy || !gapOk}>Preview</button><button className="primary" onClick={onJoinSelected} disabled={busy || !gapOk}>Join {selected.length} lines</button><button onClick={() => setJoinOpen(false)}>Cancel</button></div>
              </div>
            )}
            <div style={{ marginTop: 8 }}>
              {items.length === 0 && <div className="muted">{query ? "No alignment matches the filter." : groups.length ? "No other alignments." : "No alignments yet. Draw one, import a file, or generate from two points."}</div>}
              {items.map((a) => (
                <div key={a.id} className={`al-row ${selected.includes(a.id) ? "sel" : ""}`}>
                  <input type="checkbox" checked={selected.includes(a.id)} onChange={() => toggle(a.id)} disabled={busy} />
                  <span className="swatch" style={{ background: colorOf(a.id) }} />
                  <div className="al-name" title={a.name}>{a.name}<div className="al-sub">{a.length_km.toLocaleString()} km{a.source === "joined" && typeof a.meta.fragments === "number" ? ` · ${(a.meta.fragments as number).toLocaleString()} pieces` : ""}{a.source === "generated" && typeof a.meta.exact_cost_cr === "number" ? ` · ${Math.round(a.meta.exact_cost_cr as number).toLocaleString()} Cr · ${a.meta.curves} curves · water ${a.meta.water_km} km · tunnel ${a.meta.tunnel_km} km · ${a.meta.houses ?? 0} houses · ${a.meta.rule_violations} rule violation(s)` : ""}</div></div>
                  <span className={`badge ${a.source}`}>{a.source}</span>
                  <button className="plain" title="Zoom to" onClick={async () => { const g = geoms[a.id] ?? (await getGeometries([a.id]))[0]?.geometry; if (g) { setGeoms((s) => ({ ...s, [a.id]: g })); const bb = boundsOf([{ geometry: g }]); if (bb) mapRef.current?.fitBounds(bb); } }}>⌖</button>
                  <button className="plain" title="Rename" onClick={() => onRename(a)} disabled={busy}>✎</button>
                  <button className="plain" title="Delete" onClick={() => onDelete(a)} disabled={busy}>✕</button>
                </div>
              ))}
              {items.length < total && <button className="mini" style={{ marginTop: 4 }} onClick={() => setLimit((l) => l + PAGE)}>Show more ({(total - items.length).toLocaleString()} left)</button>}
            </div>
          </section>

          {/* ------------------------------------------------------------ 2 generate */}
          <section className="card c-gen">
            <div className="card-head">
              <Header title="2 · Generate from two points" info={<>
                <P>Give a start <strong>A</strong> and an end <strong>B</strong> (plot them on the map, type coordinates, or import a file with two points or a line) and the tool proposes several alignments between them.</P>
                <P>It searches many different routes across the terrain, avoiding no-go areas. <strong>Lakes and reservoirs are always gone around, never crossed</strong>; viaducts and long bridges are only for rivers, and tunnels only for ridges. It keeps the number of <strong>houses in the 500 m corridor</strong> the line will need to a minimum, and goes around towns and cities (dense clusters of houses with a street network). If a lake blocks the corridor, the corridor is widened by itself (if it still cannot be passed, you are told and nothing is generated). Every route is then scored with the exact rules (real gradient, tunnels, bridges, crossings).</P>
                <P><strong>The three options are of different kinds, scored on eight weighted criteria.</strong> Route length 20%, total curve length 10%, major bridge length 10%, tunnel + viaduct length 15%, ROBs 15%, forest covered 10%, houses affected 10% and power towers affected 10%. <strong>Option 1, best fit</strong>, has the highest score of 80% criteria and 20% cost. <strong>Option 2</strong> follows the flat land with no tunnel (or the least). <strong>Option 3</strong> is in between: very few tunnels and viaducts, with the criteria and cost balanced. Curves use a 1,750 m radius wherever it fits, and the grade line keeps cuts near 1.2 m and banks near 5 m unless the ground needs more.</P>
                <P>The search itself cannot apply direction-dependent rules such as river skew angle, so options can still show violations when ranked in card 3. Every option is saved in card 1.</P>
              </>} />
            </div>
            {(["a", "b"] as const).map((k) => {
              const t = k === "a" ? aText : bText;
              return (
                <div className="row" key={k}>
                  <span className="rank" style={{ background: k === "a" ? "#2e7d32" : "#c62828" }}>{k.toUpperCase()}</span>
                  <input type="text" className="num" placeholder="lon" value={t.lon} onChange={(e) => syncPoint(k, { ...t, lon: e.target.value })} disabled={busy} />
                  <input type="text" className="num" placeholder="lat" value={t.lat} onChange={(e) => syncPoint(k, { ...t, lat: e.target.value })} disabled={busy} />
                  <button className={mode === (k === "a" ? "pickA" : "pickB") ? "on" : ""} onClick={() => setMode(mode === (k === "a" ? "pickA" : "pickB") ? "none" : k === "a" ? "pickA" : "pickB")} disabled={busy}>
                    {mode === (k === "a" ? "pickA" : "pickB") ? "Click map…" : "Pick on map"}
                  </button>
                </div>
              );
            })}
            <div className="row">
              <input type="file" accept={IMPORT_TYPES} style={{ display: "none" }} id="imp-pt" onChange={(e) => { onImportPoints(e.target.files); e.target.value = ""; }} />
              <button onClick={() => document.getElementById("imp-pt")?.click()} disabled={busy}>Import points file</button>
              <span className="muted">two points, or the ends of a line</span>
            </div>
            <div className="row">
              <span style={labelStyle}>Alternatives</span>
              <select value={nAlt} onChange={(e) => setNAlt(Number(e.target.value))} disabled={busy}>{[1, 2, 3, 4, 5, 6].map((n) => <option key={n}>{n}</option>)}</select>
              <span style={labelStyle}>Corridor ± km</span>
              <select value={corridor} onChange={(e) => setCorridor(Number(e.target.value))} disabled={busy}>{[2, 3, 5, 8, 12, 20].map((n) => <option key={n}>{n}</option>)}</select>
            </div>
            {genErr && <div className="err">{genErr}</div>}
            {gen ? (
              <>
                <ProgressBar fraction={gen.fraction} label={gen.message} />
                <button onClick={() => onStop(gen, setGen)} disabled={gen.stopping || !gen.jobId}>{gen.stopping ? "Stopping…" : "Stop"}</button>
              </>
            ) : (
              <button className="primary go" onClick={onGenerate} disabled={!pa || !pb || busy || !settingsOk}>Generate alignments</button>
            )}
          </section>

          {/* ------------------------------------------------------------ 3 compare and rank */}
          <section className="card c-rank">
            <div className="card-head">
              <Header title="3 · Compare and rank" info={<>
                <P>Scores every ticked alignment on the same terrain and the same rules, and ranks them by <strong>total cost</strong> (₹ crore). The cost covers earthwork, drains, permanent way, tunnels, viaducts, bridges, ROB/RUB and power-line crossings.</P>
                <P>Alignments that break a hard rule (curve radius, river skew, gradient, no-go area, …) are listed after the ranked ones with the reasons, not dropped. Cautions (forest, mining, heritage, …) are reported with their length but are not in the cost yet.</P>
                <P>Values marked * are placeholders until confirmed. Changing them here affects this run only. Terrain comes from the free Copernicus 30 m model (surface heights, so a little high under forest), downloaded for the corridor once and kept.</P>
              </>} />
            </div>
            <div className="kv" style={{ alignItems: "center" }}>
              <span>Design speed (km/h){isPlaceholder("design_speed_kmph") ? " *" : ""}</span><input type="text" className="num" value={speed} onChange={(e) => setSpeed(e.target.value)} disabled={busy} />
              <span>Ruling gradient 1 in{isPlaceholder("ruling_gradient") ? " *" : ""}</span><input type="text" className="num" value={gradeN} onChange={(e) => setGradeN(e.target.value)} disabled={busy} />
              <span>Viaduct above fill (m){isPlaceholder("max_fill_m") ? " *" : ""}</span><input type="text" className="num" value={maxFill} onChange={(e) => setMaxFill(e.target.value)} disabled={busy} />
              <span>Tunnel below cut (m){isPlaceholder("max_cut_m") ? " *" : ""}</span><input type="text" className="num" value={maxCut} onChange={(e) => setMaxCut(e.target.value)} disabled={busy} />
              <span>Tracks (1 single, 2 double){isPlaceholder("track_factor") ? " *" : ""}</span><input type="text" className="num" value={tracks} onChange={(e) => setTracks(e.target.value)} disabled={busy} />
              <span>Terrain model</span>
              <select value={demSource} onChange={(e) => setDemSource(e.target.value)} disabled={busy}>
                {(cfg?.dem_sources ?? ["copernicus"]).map((s) => <option key={s} value={s}>{s === "copernicus" ? "Copernicus GLO-30" : s === "srtm" ? "SRTM 30 m" : s}</option>)}
              </select>
            </div>
            <div className="row"><span style={labelStyle}>Note</span><input type="text" className="grow" placeholder="optional label for this run" value={note} onChange={(e) => setNote(e.target.value)} disabled={busy} /></div>
            {runErr && <div className="err">{runErr}</div>}
            {run ? (
              <>
                <ProgressBar fraction={run.fraction} label={run.message} />
                <button onClick={() => onStop(run, setRun)} disabled={run.stopping || !run.jobId}>{run.stopping ? "Stopping…" : "Stop"}</button>
              </>
            ) : (
              <button className="primary go big" onClick={onRank} disabled={!picked.length || busy || !settingsOk}>
                Rank {picked.length} alignment{picked.length === 1 ? "" : "s"}
              </button>
            )}
          </section>

          {/* ------------------------------------------------------------ 4 results */}
          <section className="card c-result">
            <div className="card-head">
              <Header title="4 · Results" info={<>
                <P>Ranking by total cost. Click a row (or a bar) to show that alignment's details and highlight it on the map.</P>
                <P>The long section shows the ground, the designed formation level, tunnel and viaduct stretches, river crossings and rule violations along the chainage.</P>
                <P>Houses are counted in the corridor the line will need later (500 m wide) and priced as R&amp;R per house. <strong>Not in the cost:</strong> land acquisition, forest compensation, stations and yards, OHE/S&amp;T, culverts and retaining walls. Treat the totals as a comparison between alignments, not as a project estimate.</P>
              </>} />
            </div>
            {runs.length > 0 && (
              <div className="row">
                <span style={labelStyle}>Saved runs</span>
                <select className="grow" value={result?.run_id ?? ""} onChange={(e) => e.target.value && loadRun(Number(e.target.value))}>
                  <option value="">{result && result.run_id === null ? "this run" : "choose…"}</option>
                  {runs.map((r) => <option key={r.run_id} value={r.run_id}>#{r.run_id} · {r.lines} lines · {new Date(r.created_at).toLocaleString()}{r.note ? " · " + r.note : ""}</option>)}
                </select>
              </div>
            )}
            {!result && <div className="muted">Tick alignments in card 1 and press Rank.</div>}
            {result && (
              <>
                <div className="inner">
                  <table className="t">
                    <thead><tr><th>#</th><th>Alignment</th><th className="num">Cost (Cr)</th><th className="num">vs best</th><th className="num">km</th><th></th></tr></thead>
                    <tbody>
                      {result.lines.map((l) => (
                        <tr key={l.name} className={`pick ${active === l.name ? "active" : ""}`} onClick={() => setActive(l.name)}>
                          <td><span className={`rank ${l.rank ? "" : "none"}`} title={l.rank ? "Rank among alignments that meet every rule" : "Breaks a rule: this is only the cost order, not a valid rank"}>{l.rank ?? l.cost_rank ?? "–"}</span></td>
                          <td><span className="swatch" style={{ background: colorByName(l.name), display: "inline-block", marginRight: 5, verticalAlign: -2 }} />{l.name}</td>
                          <td className="num">{fmtCr(l.total_cr)}</td>
                          <td className="num">{l.rank && best !== null ? (l.total_cr - best === 0 ? "best" : "+" + fmtCr(l.total_cr - best)) : ""}</td>
                          <td className="num">{fmtKm(l.length_m)}</td>
                          <td>{l.compliant ? <span className="badge good">ok</span> : <span className="badge bad">{l.violations.length}</span>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {result.lines.some((l) => !l.compliant) && (
                    <div className="note">
                      {result.lines.some((l) => l.compliant)
                        ? "Alignments with a red count break a hard rule: they are listed after the ranked ones, ordered by cost. A grey number is only their cost order, not a valid rank."
                        : "Every alignment breaks at least one hard rule, so none can be ranked as valid. The grey numbers are only the cost order; the red counts show how many rule violations each has."}
                    </div>
                  )}
                </div>
                <Header level="sub" title="Cost breakdown (₹ crore)" />
                <div className="inner"><CostBars lines={result.lines} active={active} onPick={setActive} /></div>

                {activeLine && <LineDetail line={activeLine} design={activeId !== undefined ? designs[activeId] : undefined}
                  onZoom={(g) => { const bb = boundsOf([{ geometry: g }]); if (bb) mapRef.current?.fitBounds(bb); }} />}

                <div className="row" style={{ marginTop: 10 }}>
                  {result.run_id !== null && (
                    <>
                      <a href={exportUrl(result.run_id, "csv")}><button className="primary">Download CSV</button></a>
                      <a href={exportUrl(result.run_id, "geojson")}><button className="primary">Download GeoJSON</button></a>
                      <span className="grow" />
                      <button className="mini" onClick={onDeleteRun}>Delete run</button>
                    </>
                  )}
                </div>
                <div className="muted" style={{ marginTop: 4 }}>
                  Run {result.run_id ?? "(not saved)"} · terrain {result.summary.dem_source}{result.summary.water_mask ? " + measured river widths" : " (river widths assumed)"} · design speed {result.summary.design_speed_kmph} km/h
                </div>
              </>
            )}
          </section>

          {/* ------------------------------------------------------------ 5 map */}
          <section className="card c-map">
            <div className="card-head"><Header title="5 · Map" /></div>
            <div className="row">
              <span style={labelStyle}>Basemap</span>
              <select className="grow" value={basemapId ?? ""} onChange={(e) => setBasemapId(e.target.value || null)}>
                <option value="">None</option>
                {BASEMAPS.map((b) => <option key={b.id} value={b.id}>{b.label}</option>)}
              </select>
            </div>
            <label className="muted"><input type="checkbox" checked={showLabels} onChange={(e) => setShowLabels(e.target.checked)} /> Show alignment names on the map</label><br />
            <label className="muted" title="Bridges, viaducts, tunnels, road and power-line crossings, towns passed through and protected areas, drawn on the selected alignment of the results. Click an icon for details."><input type="checkbox" checked={showFeatures} onChange={(e) => setShowFeatures(e.target.checked)} /> Show bridges, viaducts, tunnels and other important points</label><br />
            <div className="legend" style={{ margin: "2px 0 6px 20px" }}>
              {Object.entries(ICONS).map(([k, [col, label]]) => <span key={k}><i style={{ background: col, borderRadius: "50%" }} />{label}</span>)}
            </div>
            <label className="muted" title="Each curve is drawn as a thicker stretch; red where it is sharper than the minimum radius for the design speed. Click a curve for its radius."><input type="checkbox" checked={showCurves} onChange={(e) => setShowCurves(e.target.checked)} /> Highlight curves (red = too sharp for the design speed)</label>
          </section>
          {/* ------------------------------------------------------------ 6 cache */}
          <section className="card c-cache">
            <div className="card-head">
              <Header title="6 · Cache" info={<>
                <P>Terrain and river-width files are downloaded for each corridor the first time it is scored, then kept so the next run is fast. <strong>Clear cache</strong> deletes those files, any unfinished download, and the records of finished jobs.</P>
                <P>Your alignments, runs and results are stored in the database and are <strong>not</strong> affected. Terrain is simply downloaded again when needed. Clearing is refused while a job is running.</P>
              </>} />
            </div>
            <div className="kv">
              <span>Downloaded files</span><span>{cache ? `${cache.files} (${cache.size_mb} MB)${cache.partial_files ? `, ${cache.partial_files} unfinished` : ""}` : "…"}</span>
              <span>Jobs in memory</span><span>{cache ? `${cache.jobs.running} running · ${cache.jobs.finished} finished` : "…"}</span>
            </div>
            {cacheMsg && <div className={cacheMsg.kind === "ok" ? "note" : "err"}>{cacheMsg.text}</div>}
            <div className="row">
              <button className="danger" onClick={onClearCache} disabled={busy || !cache || (cache.files === 0 && cache.jobs.finished === 0) || cache.jobs.running > 0}>Clear cache</button>
              <button className="mini" onClick={() => getCache().then(setCache)}>Refresh</button>
            </div>
          </section>
          {/* ------------------------------------------------------------ 7 limits and land use */}
          <SettingsCard cfg={cfg} onSaved={setCfg} />
        </aside>

        <div className="sidebar-resizer" style={{ left: sidebarWidth }}>
          <Resizer onResize={(d) => setSidebarWidth((w) => Math.min(MAX_SIDEBAR, Math.max(MIN_SIDEBAR, w + d)))} />
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------- details of one scored alignment
const CROSSING_NAMES: Record<string, string> = { river_major: "Bridge over a major river", stream_minor: "Minor bridge", water_body: "Water crossing", road: "Road crossing", ht: "Power line" };

function LineDetail({ line, design, onZoom }: { line: LineResult; design?: DesignInfo; onZoom: (g: LineString | RouteFeature["geometry"]) => void }) {
  const [openX, setOpenX] = useState<number | null>(null);
  const crossRows = line.crossings.filter((c) => c.angle_deg != null && CROSSING_NAMES[c.kind] && (c.cost_cr > 0 || /measured/.test(c.note))).slice(0, 80);
  const km = (v: number) => (v / 1000).toFixed(2);
  const tunnel = line.structures.filter((s) => s.type === "tunnel").reduce((a, s) => a + s.length_m, 0);
  const viaduct = line.structures.filter((s) => s.type === "viaduct").reduce((a, s) => a + s.length_m, 0);
  const count = (re: RegExp) => line.crossings.filter((c) => re.test(c.kind) && c.cost_cr > 0).length;
  const rob = line.crossings.filter((c) => c.kind === "road" && c.note.startsWith("ROB")).length;
  const rub = line.crossings.filter((c) => c.kind === "road" && c.note.startsWith("RUB")).length;
  const radii = line.curves.filter((c) => c.R).map((c) => c.R as number);
  const curveRows = (design ? design.curves : line.curves.map((c, n) => ({ n, chainage: c.chainage, R: c.R, deflection: c.deflection, length_m: null as number | null, ok: c.ok, reason: c.reason, transition: null, geometry: null }))).filter((c) => c.R);
  const sharpest = [...curveRows].sort((a, b) => (a.R as number) - (b.R as number)).slice(0, 8);
  const tooSharp = curveRows.filter((c) => !c.ok).length;
  // the important points of this line: stretches (tunnel, viaduct, town) and single points (bridge over a major river, protected area)
  const important = (line.features ?? []).filter((f) => (f.stretch || f.icon === "bridge" || f.icon === "protected") && ICONS[f.icon]).slice(0, 14);
  const grouped: Record<string, { n: number; first: string }> = {};
  for (const v of line.violations) {
    const g = (grouped[v.kind] ??= { n: 0, first: v.detail });
    g.n += 1;
  }
  return (
    <>
      <Header level="sub" title={`Details · ${line.name}`} />
      <div className="inner">
        <ProfileChart line={line} />
        <div className="kv" style={{ marginTop: 8 }}>
          <span>Length</span><span>{km(line.length_m)} km</span>
          <span>Total cost</span><span><strong>{fmtCr(line.total_cr)} Cr</strong> ({fmtCr(line.total_cr / (line.length_m / 1000))} Cr/km)</span>
          <span>Tunnel / viaduct</span><span>{km(tunnel)} km / {km(viaduct)} km</span>
          <span>Bridges</span><span>{count(/river|water/)} major · {count(/stream/)} minor</span>
          <span>Roads</span><span>{rob} ROB · {rub} RUB</span>
          <span>Power lines</span><span>{line.crossings.filter((c) => c.kind === "ht").length} crossings</span>
          <span>Curves</span><span>{line.curves.length}{radii.length ? ` · min radius ${Math.min(...radii).toLocaleString()} m` : ""}</span>
          <span>Vertical</span><span>group {line.vertical.route_group} · {line.vertical.vertical_curves.length} vertical curves</span>
          {line.social && line.social.houses !== undefined && (<>
            <span>Houses to remove</span><span><strong>{line.social.houses.toLocaleString()}</strong> in the {line.social.corridor_width_m} m corridor · R&amp;R {fmtCr(line.social.rr_cr)} Cr</span>
            <span>Towns / cities</span><span style={{ color: line.social.urban_km > 0 ? "var(--bad)" : undefined }}>{line.social.urban_km > 0 ? `passes through for ${line.social.urban_km} km` : "none passed through"}</span>
          </>)}
          {line.social && line.social.houses === undefined && line.social.buildings !== undefined && (<><span>Buildings near</span><span>{line.social.buildings.toLocaleString()}</span></>)}
        </div>
        {important.length > 0 && (
          <>
            <div style={{ ...labelStyle, marginTop: 8 }}>Important points along the line (click to zoom)</div>
            <table className="t"><tbody>
              {important.map((f, i) => (
                <tr key={i} className="pick" onClick={() => onZoom(f.geometry)}>
                  <td style={{ width: 18 }}><span className="swatch" style={{ background: ICONS[f.icon][0], borderRadius: "50%", display: "inline-block" }} /></td>
                  <td>{f.label}</td>
                </tr>
              ))}
            </tbody></table>
          </>
        )}
        {crossRows.length > 0 && (
          <>
            <div style={{ ...labelStyle, marginTop: 8 }}>Crossings along the line ({crossRows.length}) · press ⓘ for the crossing angle</div>
            <table className="t"><tbody>
              {crossRows.map((c, i) => {
                const a = c.angle_deg as number;
                return (
                  <Fragment key={i}>
                    <tr>
                      <td style={{ width: 54 }}>{(c.chainage / 1000).toFixed(2)} km</td>
                      <td>{CROSSING_NAMES[c.kind]}{c.kind === "road" && c.note ? ` (${c.note.split(" ")[0]})` : ""}</td>
                      <td className="num" style={{ width: 52 }}>{a.toFixed(0)}°</td>
                      <td style={{ width: 28 }}>
                        <button className="link" title="Crossing angle" aria-label="Crossing angle" onClick={() => setOpenX(openX === i ? null : i)} style={{ padding: "0 4px" }}>ⓘ</button>
                      </td>
                    </tr>
                    {openX === i && (
                      <tr><td colSpan={4} className="muted" style={{ paddingBottom: 6 }}>
                        The line crosses this {CROSSING_NAMES[c.kind].toLowerCase()} at <strong>{a.toFixed(1)}°</strong> (the acute angle between the line and the feature; 90° is square).
                        Skew from square: <strong>{(90 - a).toFixed(1)}°</strong>{a >= 75 ? " · close to square" : a >= 60 ? " · acceptable" : " · a sharp skew: a longer structure, check it"}.
                      </td></tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody></table>
          </>
        )}
        {curveRows.length > 0 && (
          <>
            <div style={{ ...labelStyle, marginTop: 8 }}>
              Curves: {curveRows.length}{design ? ` · minimum radius ${Math.round(design.r_min).toLocaleString()} m at this design speed` : ""} · <span style={{ color: tooSharp ? "var(--bad)" : "var(--good)" }}>{tooSharp ? `${tooSharp} too sharp` : "all meet it"}</span>
            </div>
            <table className="t">
              <thead><tr><th>At km</th><th className="num">Radius m</th><th className="num">Turns</th><th className="num">Length</th><th></th></tr></thead>
              <tbody>
                {sharpest.map((c) => (
                  <tr key={c.n} className={c.geometry ? "pick" : ""} onClick={() => c.geometry && onZoom(c.geometry)} title={c.reason || (c.geometry ? "Click to zoom to this curve" : "")}>
                    <td>{(c.chainage / 1000).toFixed(1)}</td><td className="num">{Math.round(c.R as number).toLocaleString()}</td>
                    <td className="num">{Number.isFinite(c.deflection) ? c.deflection.toFixed(0) + "°" : ""}</td><td className="num">{c.length_m ? Math.round(c.length_m) + " m" : ""}</td>
                    <td>{c.ok ? <span className="badge good">ok</span> : <span className="badge bad">sharp</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="muted" style={{ marginTop: 3 }}>
              {curveRows.length > sharpest.length ? `Sharpest ${sharpest.length} of ${curveRows.length} shown. ` : ""}
              {design?.mode === "measured" ? "This line is digitised: the radii are measured along it." : "Curves are fitted at the line's turning points (transition, arc, transition)."}
            </div>
          </>
        )}
        {Object.keys(grouped).length > 0 && (
          <>
            <div style={{ ...labelStyle, marginTop: 8, color: "var(--bad)" }}>Rule violations</div>
            {Object.entries(grouped).map(([k, g]) => (
              <div key={k} className="err" style={{ margin: "3px 0" }}><strong>{k.replace(/_/g, " ")}</strong> ×{g.n}: {g.first}</div>
            ))}
          </>
        )}
        {line.cautions.length > 0 && (
          <>
            <div style={{ ...labelStyle, marginTop: 8 }}>Cautions (not in the cost; listed by priority)</div>
            <table className="t"><tbody>
              {line.cautions.map((c) => (
                <tr key={c.layer_key}><td>{c.layer_key.replace(/[:_]/g, " ")}</td><td className="num">×{c.count}</td><td className="num">{c.length_m.toFixed(0)} m</td></tr>
              ))}
            </tbody></table>
          </>
        )}
        {line.warnings.length > 0 && <div className="note" style={{ marginTop: 6 }}>{line.warnings.slice(0, 4).join(" · ")}{line.warnings.length > 4 ? ` · +${line.warnings.length - 4} more` : ""}</div>}
      </div>
    </>
  );
}


// ---------------------------------------------------------------------------- what a join would attach to what
function JoinPreviewPanel({ p, onJoin, onClear, busy }: { p: { title: string; body: JoinBody; data: JoinPreview }; onJoin: () => void; onClear: () => void; busy: boolean }) {
  const r = p.data.report;
  const largest = r.gaps.reduce((m, g) => Math.max(m, g.gap_m), 0);
  const fmtEnd = (c: [number, number]) => `${c[1].toFixed(4)}, ${c[0].toFixed(4)}`;
  return (
    <div className="inner" style={{ margin: "8px 0", borderColor: "#ff6d00" }}>
      <div style={{ fontWeight: 700 }}>Join preview · {p.title}</div>
      <div className="muted">{r.fragments.toLocaleString()} pieces become one line of {p.data.length_km.toLocaleString()} km. Nothing is saved yet.</div>
      <div className="kv" style={{ marginTop: 6 }}>
        <span>Attached end to end</span><span>{r.attachments.toLocaleString()} joints</span>
        <span>Ends that touch</span><span>{r.touching.toLocaleString()}</span>
        <span>Gaps bridged</span><span>{r.gap_count}{r.gap_count ? ` (${r.bridged_m} m in all, largest ${largest} m)` : ""}</span>
        <span>Sharpest turn at a joint</span><span>{r.max_turn_deg}°{r.sharp_turn_count ? ` · ${r.sharp_turn_count} joint(s) above 45°` : ""}</span>
        <span>Three or more pieces meet</span><span style={{ color: r.junction_count ? "var(--bad)" : undefined }}>{r.junction_count} place(s)</span>
        {r.dropped && (r.dropped.degenerate > 0 || r.dropped.duplicates > 0) && (<><span>Left out</span><span>{r.dropped.degenerate} empty, {r.dropped.duplicates} duplicate piece(s)</span></>)}
        <span>Line starts at A</span><span>{fmtEnd(r.ends.a)}</span>
        <span>Line ends at B</span><span>{fmtEnd(r.ends.b)}</span>
      </div>
      <div className="legend" style={{ marginTop: 6 }}>
        <span><i style={{ background: "#2e7d32" }} />A</span><span><i style={{ background: "#c62828" }} />B</span>
        <span><i style={{ background: "#ff9800" }} />bridged gap</span><span><i style={{ background: "#8e24aa" }} />sharp joint</span><span><i style={{ background: "#212121" }} />junction</span>
      </div>
      {(r.sharp_turn_count > 0 || r.junction_count > 0) && <div className="note">Check the purple and black dots on the map: a sharp joint or a junction can mean a piece belongs to another line. Click a dot for details.</div>}
      <div className="row" style={{ marginTop: 6 }}>
        <button className="primary go" onClick={onJoin} disabled={busy}>Join now</button>
        <button onClick={onClear}>Clear preview</button>
      </div>
    </div>
  );
}
