import { useRef } from "react";

/** A draggable vertical divider between the side panel and the map. */
export default function Resizer({ onResize }: { onResize: (deltaX: number) => void }) {
  const last = useRef(0);
  function down(e: React.MouseEvent) {
    e.preventDefault();
    last.current = e.clientX;
    const move = (m: MouseEvent) => {
      onResize(m.clientX - last.current);
      last.current = m.clientX;
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  }
  return (
    <div
      onMouseDown={down}
      style={{ width: 6, cursor: "col-resize", background: "rgba(255,255,255,0.12)", borderLeft: "1px solid rgba(255,255,255,0.35)", borderRight: "1px solid rgba(255,255,255,0.35)", flexShrink: 0 }}
    />
  );
}
