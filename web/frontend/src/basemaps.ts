// XYZ tile services that need no key. Attribution is shown on the map. The Google tiles are used the way the Google Maps web page does;
// their terms limit that to light, interactive viewing (no bulk download or redistribution), so keep them for looking at the map.
export interface Basemap {
  id: string;
  label: string;
  tiles: string;
  attribution: string;
  maxzoom?: number;
  overlay?: string;     // a second, transparent tile layer drawn over the first (labels)
}

const GOOGLE = "© Google";

export const BASEMAPS: Basemap[] = [
  { id: "google-hybrid", label: "Google Hybrid (satellite + labels)", tiles: "https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}", attribution: GOOGLE, maxzoom: 20 },
  { id: "google-satellite", label: "Google Satellite", tiles: "https://mt1.google.com/vt/lyrs=s&x={x}&y={y}&z={z}", attribution: GOOGLE, maxzoom: 20 },
  { id: "google-roads", label: "Google Roadmap", tiles: "https://mt1.google.com/vt/lyrs=m&x={x}&y={y}&z={z}", attribution: GOOGLE, maxzoom: 20 },
  { id: "google-terrain", label: "Google Terrain", tiles: "https://mt1.google.com/vt/lyrs=p&x={x}&y={y}&z={z}", attribution: GOOGLE, maxzoom: 18 },
  { id: "osm", label: "OpenStreetMap", tiles: "https://tile.openstreetmap.org/{z}/{x}/{y}.png", attribution: "© OpenStreetMap contributors", maxzoom: 19 },
  {
    id: "satellite",
    label: "Satellite (Esri)",
    tiles: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution: "Imagery © Esri, Maxar, Earthstar Geographics",
    maxzoom: 18,
  },
  {
    id: "esri-hybrid",
    label: "Satellite + labels (Esri)",
    tiles: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    attribution: "Imagery © Esri, Maxar, Earthstar Geographics",
    maxzoom: 18,
    overlay: "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}",
  },
  { id: "esri-street", label: "Streets (Esri)", tiles: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}", attribution: "© Esri, HERE, Garmin, OpenStreetMap contributors", maxzoom: 19 },
  { id: "esri-topo", label: "Topographic (Esri)", tiles: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}", attribution: "© Esri, HERE, Garmin, USGS, NGA", maxzoom: 19 },
  { id: "carto-light", label: "Light (CARTO)", tiles: "https://a.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png", attribution: "© OpenStreetMap contributors © CARTO", maxzoom: 20 },
  { id: "carto-dark", label: "Dark (CARTO)", tiles: "https://a.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png", attribution: "© OpenStreetMap contributors © CARTO", maxzoom: 20 },
  { id: "topo", label: "Topographic (OpenTopoMap)", tiles: "https://a.tile.opentopomap.org/{z}/{x}/{y}.png", attribution: "© OpenTopoMap (CC-BY-SA), © OpenStreetMap contributors", maxzoom: 17 },
];

export const findBasemap = (id: string | null) => BASEMAPS.find((b) => b.id === id);
