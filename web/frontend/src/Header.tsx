import { useEffect, useRef, useState, type ReactNode } from "react";

export const labelStyle = { fontSize: 12, fontWeight: "bold", color: "var(--t2)", margin: "4px 0" } as const;

// A section title with a small "i" button; clicking it opens an explanation card over the panel, so the panel
// itself holds only controls and results. The card closes on a click elsewhere or on Escape.
export default function Header({ title, info, level = "section" }: { title: ReactNode; info?: ReactNode; level?: "page" | "section" | "sub" }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  const text =
    level === "page" ? <h3 style={{ flex: 1, margin: 0 }}>{title}</h3> : level === "section" ? <h4 style={{ flex: 1, margin: 0 }}>{title}</h4> : <div style={{ ...labelStyle, flex: 1, margin: 0 }}>{title}</div>;
  return (
    <div ref={ref} style={{ position: "relative", display: "flex", alignItems: "center", gap: 6, margin: level === "sub" ? "4px 0" : "0 0 8px" }}>
      {text}
      {info && (
        <button
          type="button"
          className="plain"
          onClick={() => setOpen((o) => !o)}
          aria-label="More information"
          aria-expanded={open}
          title="More information"
          style={{
            width: 18, height: 18, flexShrink: 0, padding: 0, borderRadius: "50%",
            border: `1px solid ${open ? "#33658A" : "var(--t3)"}`, background: open ? "#33658A" : "var(--surface)", color: open ? "#fff" : "var(--t2)",
            fontFamily: "Georgia, serif", fontStyle: "italic", fontWeight: "bold", fontSize: 12, lineHeight: "16px", textAlign: "center",
          }}
        >
          i
        </button>
      )}
      {open && info && (
        <div
          role="dialog"
          style={{
            position: "absolute", top: "100%", left: 0, right: 0, marginTop: 4, zIndex: 30, background: "var(--surface)", border: "1px solid var(--rule)",
            borderRadius: 6, boxShadow: "0 4px 14px rgba(0,0,0,0.18)", padding: "10px 12px", fontSize: 12, lineHeight: 1.45, color: "var(--t1)",
            fontWeight: "normal", maxHeight: "60vh", overflowY: "auto",
          }}
        >
          {info}
        </div>
      )}
    </div>
  );
}

export function P({ children }: { children: ReactNode }) {
  return <p style={{ margin: "0 0 6px" }}>{children}</p>;
}
