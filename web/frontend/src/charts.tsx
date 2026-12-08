import { useState } from "react";
import type { LineResult } from "./api";
import { COST_ITEMS, fmtCr } from "./format";

/** One stacked bar per alignment, all on the same scale, so the cost drivers can be compared at a glance. */
export function CostBars({ lines, active, onPick }: { lines: LineResult[]; active: string | null; onPick: (name: string) => void }) {
  const max = Math.max(...lines.map((l) => l.total_cr), 1);
  const used = COST_ITEMS.filter((c) => lines.some((l) => (l.cost[c.key] ?? 0) > 0));
  return (
    <div>
      {lines.map((l) => (
        <div key={l.name} onClick={() => onPick(l.name)} style={{ cursor: "pointer", marginBottom: 6, opacity: active && active !== l.name ? 0.55 : 1 }}>
          <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5 }}>
            <span style={{ fontWeight: active === l.name ? 700 : 500 }}>{l.name}</span>
            <span>{fmtCr(l.total_cr)} Cr</span>
          </div>
          <div style={{ display: "flex", height: 13, width: `${(l.total_cr / max) * 100}%`, minWidth: 4, borderRadius: 3, overflow: "hidden", background: "var(--rule)" }}>
            {used.map((c) => {
              const v = l.cost[c.key] ?? 0;
              return v > 0 ? <div key={c.key} title={`${c.label}: ${fmtCr(v)} Cr`} style={{ width: `${(v / l.total_cr) * 100}%`, background: c.color }} /> : null;
            })}
          </div>
        </div>
      ))}
      <div className="legend">
        {used.map((c) => (
          <span key={c.key}>
            <i style={{ background: c.color }} />
            {c.label}
          </span>
        ))}
      </div>
    </div>
  );
}

const W = 340, H = 150, ML = 34, MR = 8, MT = 8, MB = 20;

/** Long section: ground, formation level, structures (tunnel / viaduct bands) and crossings along the chainage. */
export function ProfileChart({ line }: { line: LineResult }) {
  const [hover, setHover] = useState<number | null>(null);
  const { chainage: ch, ground, formation } = line.profile;
  if (ch.length < 2) return null;
  const x0 = ch[0], x1 = ch[ch.length - 1];
  const all = [...ground, ...formation];
  let y0 = Math.min(...all), y1 = Math.max(...all);
  if (y1 - y0 < 10) { y0 -= 5; y1 += 5; }
  const pad = (y1 - y0) * 0.08;
  y0 -= pad; y1 += pad;
  const X = (c: number) => ML + ((c - x0) / (x1 - x0)) * (W - ML - MR);
  const Y = (z: number) => H - MB - ((z - y0) / (y1 - y0)) * (H - MT - MB);
  const path = (z: number[]) => z.map((v, i) => `${i ? "L" : "M"}${X(ch[i]).toFixed(1)},${Y(v).toFixed(1)}`).join(" ");
  const area = `${path(ground)} L${X(x1)},${H - MB} L${X(x0)},${H - MB} Z`;
  const ticks = 5;
  const idx = hover === null ? null : Math.max(0, Math.min(ch.length - 1, Math.round(((hover - ML) / (W - ML - MR)) * (ch.length - 1))));
  return (
    <div>
      <svg className="chart" viewBox={`0 0 ${W} ${H}`} width="100%" style={{ display: "block" }}
        onMouseMove={(e) => { const r = e.currentTarget.getBoundingClientRect(); setHover(((e.clientX - r.left) / r.width) * W); }} onMouseLeave={() => setHover(null)}>
        {line.structures.map((s, i) => (
          <rect key={i} x={X(s.from)} y={MT} width={Math.max(1.5, X(s.to) - X(s.from))} height={H - MT - MB} fill={s.type === "tunnel" ? "#7e57c2" : "#F26419"} opacity={0.22}>
            <title>{`${s.type} ${(s.length_m).toFixed(0)} m`}</title>
          </rect>
        ))}
        <path className="ground" d={area} />
        <path className="form" d={path(formation)} />
        {line.crossings.filter((c) => /river|water/.test(c.kind)).map((c, i) => <line key={i} x1={X(c.chainage)} x2={X(c.chainage)} y1={H - MB - 7} y2={H - MB} stroke="#1e88e5" strokeWidth={3}><title>{`${c.kind} ${c.note}`}</title></line>)}
        {line.violations.filter((v) => v.kind !== "dem_gap").map((v, i) => <circle key={i} cx={X(v.from)} cy={MT + 4} r={3.2} fill="#b00020"><title>{`${v.kind}: ${v.detail}`}</title></circle>)}
        <line className="axis" x1={ML} x2={W - MR} y1={H - MB} y2={H - MB} />
        <line className="axis" x1={ML} x2={ML} y1={MT} y2={H - MB} />
        {Array.from({ length: ticks + 1 }, (_, i) => x0 + ((x1 - x0) * i) / ticks).map((c, i) => <text key={i} x={X(c)} y={H - 6} textAnchor="middle">{(c / 1000).toFixed(c > 20000 ? 0 : 1)}</text>)}
        {[y0 + pad, (y0 + y1) / 2, y1 - pad].map((z, i) => <text key={i} x={ML - 3} y={Y(z) + 3} textAnchor="end">{z.toFixed(0)}</text>)}
        <text x={W - MR} y={MT + 8} textAnchor="end">km · m</text>
        {idx !== null && <line x1={X(ch[idx])} x2={X(ch[idx])} y1={MT} y2={H - MB} stroke="#F26419" strokeWidth={1} />}
      </svg>
      <div className="muted" style={{ minHeight: 16 }}>
        {idx !== null ? `ch ${(ch[idx] / 1000).toFixed(2)} km · ground ${ground[idx].toFixed(1)} m · formation ${formation[idx].toFixed(1)} m · ${(formation[idx] - ground[idx] >= 0 ? "fill " : "cut ") + Math.abs(formation[idx] - ground[idx]).toFixed(1)} m` : "Move over the chart for levels. Bands: purple tunnel, orange viaduct; red dots are rule violations."}
      </div>
    </div>
  );
}
