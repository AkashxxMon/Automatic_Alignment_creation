// REST client for the MCA backend (same origin; the Vite dev server proxies /api).
import type { LineString, MultiLineString, Point } from "geojson";

export type LonLat = [number, number];
export type Source = "drawn" | "imported" | "generated" | "joined";

export interface Alignment {
  id: number;
  name: string;
  source: Source;
  geometry: LineString;
  meta: Record<string, unknown>;
  length_km: number;
  created_at: string;
}

export interface AlignmentSummary {
  id: number;
  name: string;
  source: Source;
  length_km: number;
  n_points: number;
  meta: Record<string, unknown>;
  created_at: string;
}
export interface GroupInfo { base: string; count: number; length_km: number; first_id: number; source: string }
export interface JoinJoint { at: [number, number]; gap_m: number; turn_deg: number; between: string[] }
export interface JoinReport {
  fragments: number;
  attachments: number;
  touching: number;
  gap_count: number;
  bridged_m: number;
  gaps: JoinJoint[];
  max_turn_deg: number;
  sharp_turns: JoinJoint[];
  sharp_turn_count: number;
  junctions: { at: [number, number]; pieces: number }[];
  junction_count: number;
  ends: { a: [number, number]; b: [number, number] };
  length_m: number;
  dropped?: { degenerate: number; duplicates: number };
}
export interface JoinBody {
  alignment_ids?: number[];
  group_base?: string;
  all_groups?: boolean;
  name?: string;
  order?: "auto" | "listed";
  max_gap_m: number;
  reverse?: boolean;
  keep_originals: boolean;
}
export interface JoinResult { joined: { alignment: Alignment; report: JoinReport }[]; failed: { name: string; reason: string }[]; originals_deleted: boolean }

export interface Violation { kind: string; from: number; to: number; detail: string; geometry?: LineString | Point }
export interface DesignCurve { n: number; chainage: number; R: number | null; deflection: number; length_m: number | null; ok: boolean; reason: string; transition: number | null; geometry: LineString | null }
export interface DesignInfo { id: number; name: string; mode: "fitted" | "measured"; r_min: number; length_m: number; geometry: LineString; curves: DesignCurve[]; n_below_rmin: number }
export interface RouteFeature { icon: string; geometry: LineString | Point; label: string; stretch: boolean }
export interface Structure { type: "tunnel" | "viaduct"; from: number; to: number; length_m: number }
export interface Crossing { kind: string; chainage: number; cost_cr: number; note: string; weight?: number | null; angle_deg?: number | null }
export interface Caution { layer_key: string; count: number; length_m: number; priority: number }
export interface CurveInfo { chainage: number; R: number | null; deflection: number; ok: boolean; reason: string }

export interface LineResult {
  name: string;
  rank: number | null;
  cost_rank?: number;
  geometry?: LineString;
  length_m: number;
  total_cr: number;
  compliant: boolean;
  cost: Record<string, number>;
  violations: Violation[];
  warnings: string[];
  cautions: Caution[];
  structures: Structure[];
  crossings: Crossing[];
  curves: CurveInfo[];
  vertical: { route_group: string; sections: { a: number; b: number; g: number }[]; vertical_curves: { chainage: number; dg: number; length_m: number }[]; stations: number[] };
  profile: { chainage: number[]; ground: number[]; formation: number[] };
  social: { houses: number; rr_cr: number; corridor_width_m: number; urban_km: number; buildings?: number; footprint_m2?: number } | null;
  features?: RouteFeature[];
  not_included: string[];
}

export interface RunPayload {
  run_id: number | null;
  created_at?: string;
  note?: string;
  summary: { dem_source: string; water_mask: boolean; design_speed_kmph: number; ranked: { rank: number; line: string; total_cr: number; delta_vs_best_cr: number; length_km: number }[]; non_compliant: string[] };
  lines: LineResult[];
}

export interface RunListItem { run_id: number; created_at: string; note: string; lines: number; best_cr: number | null }

export interface JobState {
  id: string;
  kind: string;
  state: "running" | "done" | "error" | "stopped";
  fraction: number;
  message: string;
  result: unknown;
  error: string | null;
  elapsed_s: number;
}

export interface ParamInfo { value: unknown; status: "placeholder" | "confirmed" | "source"; note: string | null }
export interface AppConfig {
  params: Record<string, ParamInfo>;
  rates: Record<string, number>;
  ht_rates: Record<string, number>;
  road_widths: { group: string; width_m: number }[];
  dem_sources: string[];
  max_lines_per_run: number;
  limit_keys: string[];
  lulc: LulcRow[];
  forest_rule: ForestRule;
}
export type LulcRule = "weight" | "caution" | "nogo" | "ignore";
export type ForestRule = "nogo" | "caution" | "ignore";
export interface LulcRow { key: string; label: string; rule: LulcRule; weight: number; status: "placeholder" | "confirmed"; note: string | null }
export interface SettingsBody { limits?: Record<string, number>; lulc?: { key: string; rule: LulcRule; weight: number }[]; forest_rule?: ForestRule }

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const b = await res.json();
      msg = typeof b.detail === "string" ? b.detail : JSON.stringify(b.detail);
    } catch { /* keep the status text */ }
    throw new Error(msg);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

const post = (url: string, body: unknown) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const getHealth = () => fetch("/api/health").then((r) => json<{ ok: boolean; database: string; postgis: string }>(r));
export const getConfig = () => fetch("/api/config").then((r) => json<AppConfig>(r));

export const listSummary = (q: string, limit: number, offset = 0) =>
  fetch(`/api/alignments/summary?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`).then((r) => json<{ total: number; items: AlignmentSummary[] }>(r));
export const listGroups = () => fetch("/api/alignments/groups").then((r) => json<GroupInfo[]>(r));
export async function getGeometries(ids: number[]): Promise<{ id: number; name: string; geometry: LineString }[]> {
  const out: { id: number; name: string; geometry: LineString }[] = [];
  for (let i = 0; i < ids.length; i += 400) {
    out.push(...(await fetch(`/api/alignments/geometry?ids=${ids.slice(i, i + 400).join(",")}`).then((r) => json<{ id: number; name: string; geometry: LineString }[]>(r))));
  }
  return out;
}
export const getGroupGeometry = (base: string) =>
  fetch(`/api/alignments/geometry?base=${encodeURIComponent(base)}`).then((r) => json<{ geometry: MultiLineString; count: number }>(r));
export const joinAlignments = (body: JoinBody) => post("/api/alignments/join", body).then((r) => json<JoinResult>(r));
export const deleteBulk = (body: { ids?: number[]; group_base?: string }) => post("/api/alignments/delete", body).then((r) => json<{ deleted: number }>(r));
export const createAlignment = (name: string, coordinates: LonLat[], source: Source = "drawn") =>
  post("/api/alignments", { name, coordinates, source }).then((r) => json<Alignment>(r));
export const renameAlignment = (id: number, name: string) =>
  fetch(`/api/alignments/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) }).then((r) => json<Alignment>(r));
export const deleteAlignment = (id: number) => fetch(`/api/alignments/${id}`, { method: "DELETE" }).then((r) => json<void>(r));

export function importAlignments(files: File[], opts?: { join: boolean; maxGap: number }) {
  const f = new FormData();
  files.forEach((x) => f.append("files", x));
  if (opts?.join) {
    f.append("join", "true");
    f.append("max_gap_m", String(opts.maxGap));
  }
  return fetch("/api/alignments/import", { method: "POST", body: f }).then((r) => json<{ created: Alignment[]; skipped: { file: string; reason: string }[] }>(r));
}

export function importPoints(file: File) {
  const f = new FormData();
  f.append("file", file);
  return fetch("/api/points/import", { method: "POST", body: f }).then((r) => json<{ points: { name: string; lon: number; lat: number }[] }>(r));
}

export const startGenerate = (body: { a: LonLat; b: LonLat; corridor_km: number; n_alternatives: number; dem_source: string; overrides: Record<string, unknown> }) =>
  post("/api/generate", body).then((r) => json<{ job_id: string }>(r));
export const startRun = (body: { alignment_ids: number[]; overrides: Record<string, unknown>; dem_source: string; note: string }) =>
  post("/api/runs", body).then((r) => json<{ job_id: string }>(r));

export const getJob = (id: string) => fetch(`/api/jobs/${id}`).then((r) => json<JobState>(r));
export const cancelJob = (id: string) => fetch(`/api/jobs/${id}/cancel`, { method: "POST" }).then((r) => json<{ stopping: boolean }>(r));

export class JobStopped extends Error {
  constructor() {
    super("Stopped");
  }
}

/** Polls a job until it ends; resolves with its result, rejects on failure (or JobStopped after Stop). */
export async function waitForJob<T>(jobId: string, onProgress: (fraction: number, message: string) => void): Promise<T> {
  for (;;) {
    const j = await getJob(jobId);
    onProgress(j.fraction, j.message);
    if (j.state === "done") return j.result as T;
    if (j.state === "error") throw new Error(j.error ?? "The job failed");
    if (j.state === "stopped") throw new JobStopped();
    await new Promise((r) => setTimeout(r, 800));
  }
}

export const listRuns = () => fetch("/api/runs").then((r) => json<RunListItem[]>(r));
export const getRun = (id: number) => fetch(`/api/runs/${id}`).then((r) => json<RunPayload>(r));
export const deleteRun = (id: number) => fetch(`/api/runs/${id}`, { method: "DELETE" }).then((r) => json<void>(r));
export const exportUrl = (id: number, kind: "csv" | "geojson") => `/api/runs/${id}/export.${kind}`;

export const getDesign = (ids: number[], speed?: number) =>
  fetch(`/api/alignments/design?ids=${ids.join(",")}${speed ? `&speed=${speed}` : ""}`).then((r) => json<DesignInfo[]>(r));

export interface ImportLayer { file: string; count: number; length_km: number; imported_at: string; fragments: number }
export const listImports = () => fetch("/api/imports").then((r) => json<ImportLayer[]>(r));
export const deleteImportLayer = (file: string) => post("/api/imports/delete", { file }).then((r) => json<{ deleted: number; ids: number[] }>(r));
export const deleteAllImportLayers = () => post("/api/imports/delete", { all: true, confirm: "DELETE ALL IMPORTED" }).then((r) => json<{ deleted: number; ids: number[] }>(r));

export interface CacheInfo { files: number; size_mb: number; partial_files: number; jobs: { running: number; finished: number } }
export const getCache = () => fetch("/api/cache").then((r) => json<CacheInfo>(r));
export const clearCache = () => post("/api/cache/clear", {}).then((r) => json<{ deleted_files: number; freed_mb: number; jobs_removed: number }>(r));

export interface JoinPreview { name: string; geometry: LineString; report: JoinReport; length_km: number }
export const previewJoin = (body: JoinBody) => post("/api/alignments/join/preview", body).then((r) => json<JoinPreview>(r));
export const saveSettings = (body: SettingsBody) =>
  fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then((r) => json<AppConfig>(r));
