export default function ProgressBar({ fraction, label }: { fraction: number; label: string }) {
  const pct = Math.round(Math.min(1, Math.max(0, fraction)) * 100);
  return (
    <div style={{ margin: "6px 0" }}>
      <div style={{ fontSize: 11, color: "var(--t2)", marginBottom: 2 }}>
        {label} · {pct}%
      </div>
      <div style={{ height: 6, background: "var(--rule)", borderRadius: 3, overflow: "hidden" }}>
        <div style={{ height: "100%", width: `${pct}%`, background: "#33658A", transition: "width 0.3s" }} />
      </div>
    </div>
  );
}
