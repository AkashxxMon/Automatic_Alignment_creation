export const COST_ITEMS: { key: string; label: string; color: string }[] = [
  { key: "earth", label: "Earthwork", color: "#8d6e63" },
  { key: "drains", label: "Drains", color: "#a1887f" },
  { key: "permanent_way", label: "Permanent way", color: "#607d8b" },
  { key: "tunnel", label: "Tunnel", color: "#7e57c2" },
  { key: "viaduct", label: "Viaduct", color: "#F26419" },
  { key: "major_bridge", label: "Major bridge", color: "#1e88e5" },
  { key: "minor_bridge", label: "Minor bridge", color: "#64b5f6" },
  { key: "rob", label: "ROB", color: "#c62828" },
  { key: "rub", label: "RUB", color: "#ef9a9a" },
  { key: "ht_crossings", label: "HT crossings", color: "#F6AE2D" },
  { key: "rr", label: "R&R (houses)", color: "#6d4c41" },
];

export const fmtCr = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 0 });
export const fmtKm = (m: number) => (m / 1000).toFixed(2);
