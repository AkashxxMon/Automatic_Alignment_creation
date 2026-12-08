import { useEffect, useState } from "react";
import Header, { P, labelStyle } from "./Header";
import { saveSettings, type AppConfig, type ForestRule, type LulcRule } from "./api";

const LIMITS: { key: string; label: string; hint: string }[] = [
  { key: "bridge_max_major_m", label: "Longest bridge over a major river", hint: "A longer crossing of a major river is reported as a rule violation." },
  { key: "bridge_max_minor_m", label: "Longest bridge over a minor river / stream", hint: "Anything longer is not a stream: it is reported as a violation." },
  { key: "viaduct_max_m", label: "Longest single viaduct", hint: "A viaduct longer than this is reported as a rule violation." },
  { key: "tunnel_max_m", label: "Longest single tunnel", hint: "A tunnel longer than this is reported as a rule violation." },
  { key: "structure_straight_extra_m", label: "Straight track before and after a structure", hint: "A bridge, viaduct or tunnel, and this much track on each side of it, must be straight (no curve). 0 switches the rule off." },
];
const ZERO_OK = new Set(["structure_straight_extra_m"]);
const RULES: { v: LulcRule; label: string }[] = [
  { v: "weight", label: "weight only" }, { v: "caution", label: "caution (listed)" }, { v: "nogo", label: "no-go" }, { v: "ignore", label: "ignore" },
];
const FOREST: { v: ForestRule; label: string }[] = [{ v: "nogo", label: "no-go zone" }, { v: "caution", label: "caution only" }, { v: "ignore", label: "ignore" }];

interface Row { rule: LulcRule; weight: string }

// Structure length limits, land-use weights and the forest rule. Saved to the database; used by the next run or generation.
export default function SettingsCard({ cfg, onSaved }: { cfg: AppConfig | null; onSaved: (c: AppConfig) => void }) {
  const [limits, setLimits] = useState<Record<string, string>>({});
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [forest, setForest] = useState<ForestRule>("caution");
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [showCodes, setShowCodes] = useState(false);

  useEffect(() => {          // load (and reload after a save) the stored values
    if (!cfg) return;
    setLimits(Object.fromEntries(LIMITS.map((l) => [l.key, String(cfg.params[l.key]?.value ?? "")])));
    setRows(Object.fromEntries((cfg.lulc ?? []).map((r) => [r.key, { rule: r.rule, weight: String(r.weight) }])));
    setForest(cfg.forest_rule);
  }, [cfg]);

  if (!cfg) return null;
  const setRow = (k: string, p: Partial<Row>) => setRows((r) => ({ ...r, [k]: { ...r[k], ...p } }));
  const bad = LIMITS.some((l) => !(ZERO_OK.has(l.key) ? Number(limits[l.key]) >= 0 && limits[l.key] !== "" : Number(limits[l.key]) > 0)) || Object.values(rows).some((r) => !(Number(r.weight) >= 1));

  const onSave = async () => {
    setSaving(true);
    setMsg(null);
    try {
      const c = await saveSettings({
        limits: Object.fromEntries(LIMITS.map((l) => [l.key, Number(limits[l.key])])),
        lulc: Object.entries(rows).map(([key, r]) => ({ key, rule: r.rule, weight: Number(r.weight) })),
        forest_rule: forest,
      });
      onSaved(c);
      setMsg({ kind: "ok", text: "Saved. The next run or route generation uses these values." });
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setSaving(false);
    }
  };

  const list = cfg.lulc ?? [];
  const groups = list.filter((r) => r.key.length === 2);
  const detail = list.filter((r) => r.key.length > 2);
  const line = (r: (typeof list)[number]) => (
    <tr key={r.key} title={r.note ?? ""}>
      <td>{r.label}<div className="muted" style={{ fontSize: 11 }}>{r.key}{r.status === "placeholder" ? " · placeholder" : ""}</div></td>
      <td>
        <select value={rows[r.key]?.rule ?? r.rule} onChange={(e) => setRow(r.key, { rule: e.target.value as LulcRule })}>
          {RULES.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}
        </select>
      </td>
      <td className="num"><input type="text" className="num" style={{ width: 52 }} value={rows[r.key]?.weight ?? String(r.weight)} onChange={(e) => setRow(r.key, { weight: e.target.value })} /></td>
    </tr>
  );

  return (
    <section className="card c-limits">
      <div className="card-head">
        <Header title="7 · Limits and land use" info={<>
          <P><strong>Structure limits.</strong> The longest single bridge, viaduct and tunnel allowed, and the straight track required before and after each structure (default 50 m; box culverts and RUBs under 10 m are exempt). A scored alignment that breaks one gets a rule violation. Values marked placeholder are assumptions until confirmed.</P>
          <P><strong>Forest.</strong> Forest is sometimes a no-go zone. Choose separately for the land-use map's forest classes and for the forest divisions / reserve forest layer (FSI). <em>No-go</em>: route generation will not enter it and a drawn line that does breaks a rule. <em>Caution</em>: the length crossed is listed in the results. <em>Ignore</em>: not used.</P>
          <P><strong>Land-use weights.</strong> Route generation multiplies the cost of ground by the weight of its land-use class (1 = no extra cost, 3 = three times), so lines prefer wasteland and farmland over built-up land, water or forest. It is a preference, not a rupee cost. A finer row (a built-up type, or one class code) overrides its group.</P>
        </>} />
      </div>

      <div style={labelStyle}>Structure limits (m)</div>
      <table className="t"><tbody>
        {LIMITS.map((l) => (
          <tr key={l.key} title={l.hint}>
            <td>{l.label}{cfg.params[l.key]?.status === "placeholder" && <span className="muted"> · placeholder</span>}</td>
            <td className="num"><input type="text" className="num" style={{ width: 72 }} value={limits[l.key] ?? ""} onChange={(e) => setLimits((s) => ({ ...s, [l.key]: e.target.value }))} /></td>
          </tr>
        ))}
      </tbody></table>

      <div style={{ ...labelStyle, marginTop: 8 }}>Forest</div>
      <table className="t"><tbody>
        <tr title="Forest classes (FR...) of the land-use map">
          <td>Forest in the land-use map</td>
          <td><select value={rows["FR"]?.rule === "weight" ? "caution" : (rows["FR"]?.rule as ForestRule) ?? "caution"} disabled={!rows["FR"]}
            onChange={(e) => setRow("FR", { rule: e.target.value as LulcRule })}>{FOREST.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}</select></td>
        </tr>
        <tr title="Forest divisions / reserve forest layer (FSI)">
          <td>Reserve forest (FSI divisions)</td>
          <td><select value={forest} onChange={(e) => setForest(e.target.value as ForestRule)}>{FOREST.map((o) => <option key={o.v} value={o.v}>{o.label}</option>)}</select></td>
        </tr>
      </tbody></table>

      <div style={{ ...labelStyle, marginTop: 8 }}>Land-use weights by group</div>
      {groups.length === 0 ? <div className="note">No weights in the database yet. Run <code>scripts/db_init.py</code> once.</div> : (
        <table className="t">
          <thead><tr><th>Class</th><th>Rule</th><th className="num">Weight</th></tr></thead>
          <tbody>{groups.map(line)}</tbody>
        </table>
      )}
      {detail.length > 0 && (
        <>
          <button className="mini" style={{ marginTop: 6 }} onClick={() => setShowCodes((v) => !v)}>{showCodes ? "Hide" : "Show"} finer rows ({detail.length})</button>
          {showCodes && <table className="t"><tbody>{detail.map(line)}</tbody></table>}
        </>
      )}

      {msg && <div className={msg.kind === "ok" ? "note" : "err"} style={{ marginTop: 6 }}>{msg.text}</div>}
      <div className="row" style={{ marginTop: 8 }}>
        <button className="primary" onClick={onSave} disabled={saving || bad || list.length === 0}>{saving ? "Saving…" : "Save"}</button>
        {bad && <span className="muted">Limits must be above 0 and weights at least 1.</span>}
      </div>
    </section>
  );
}
