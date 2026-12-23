"use client";

import "maplibre-gl/dist/maplibre-gl.css";
import { useEffect, useRef, useState } from "react";
import type { GeoJSONSource, Map as MlMap, Marker, StyleSpecification } from "maplibre-gl";
import type { Incident, SpeedsCollection } from "@/lib/api-types";
import { confidence, slowdownBin, speedRatio, SLOWDOWN_COLORS } from "@/lib/speed";

interface Props {
  speeds: SpeedsCollection;
  incidents: Incident[];
  theme: "light" | "dark";
  showEstimated: boolean;
  selectedSegment: string | null;
  focusIncident: Incident | null;
  onSelectSegment: (id: string | null) => void;
  onSelectIncident: (id: string) => void;
}

// OpenFreeMap: free vector basemaps, no key. If they can't be reached the map
// still draws the streets on a plain background.
const BASEMAP = {
  light: "https://tiles.openfreemap.org/styles/positron",
  dark: "https://tiles.openfreemap.org/styles/dark",
};
const AUSTIN: [number, number] = [-97.7405, 30.2805];

function blankStyle(theme: "light" | "dark"): StyleSpecification {
  return {
    version: 8,
    sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": theme === "dark" ? "#1f2328" : "#f2f3f0" } }],
  };
}

async function loadStyle(theme: "light" | "dark"): Promise<string | StyleSpecification> {
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 4000);
    const res = await fetch(BASEMAP[theme], { method: "HEAD", signal: ctrl.signal });
    clearTimeout(t);
    if (res.ok) return BASEMAP[theme];
  } catch {
    // offline or blocked
  }
  return blankStyle(theme);
}

/** Adds the computed bin + confidence to each feature, so the map style can read them. */
function decorate(speeds: SpeedsCollection) {
  return {
    type: "FeatureCollection" as const,
    features: speeds.features.map((f) => ({
      ...f,
      properties: { ...f.properties, bin: slowdownBin(speedRatio(f.properties)), conf: confidence(f.properties) },
    })),
  };
}

function incidentMarker(rank: number, active: boolean): HTMLElement {
  const el = document.createElement("button");
  el.type = "button";
  el.className = "incident-marker";
  el.style.cssText = [
    "width:28px;height:28px;border-radius:50%;display:grid;place-items:center;cursor:pointer",
    "font:700 13px/1 system-ui,sans-serif;color:#fff;background:#c2401a",
    `border:2.5px solid #fff;box-shadow:0 0 0 ${active ? 5 : 3}px rgba(194,64,26,${active ? 0.45 : 0.3}),0 2px 6px rgba(0,0,0,.3)`,
  ].join(";");
  el.textContent = String(rank);
  return el;
}

export default function SpeedMap(props: Props) {
  const { speeds, incidents, theme, showEstimated, selectedSegment, focusIncident, onSelectSegment, onSelectIncident } =
    props;
  const box = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MlMap | null>(null);
  const markers = useRef<Marker[]>([]);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const handlers = useRef({ onSelectSegment, onSelectIncident });
  useEffect(() => {
    handlers.current = { onSelectSegment, onSelectIncident };
  });

  // Create the map (again when the theme flips, since the basemap changes).
  useEffect(() => {
    let cancelled = false;
    let map: MlMap | null = null;
    (async () => {
      const [maplibregl, style] = await Promise.all([import("maplibre-gl"), loadStyle(theme)]);
      if (cancelled || !box.current) return;
      maplibregl.setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");
      let m: MlMap;
      try {
        m = new maplibregl.Map({
          container: box.current,
          style,
          center: AUSTIN,
          zoom: 13,
          attributionControl: { compact: true },
          cooperativeGestures: false,
        });
      } catch {
        setFailed(true);
        return;
      }
      map = m;
      mapRef.current = m;
      m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
      m.on("load", () => {
        const colors = SLOWDOWN_COLORS[theme];
        const color = [
          "match",
          ["get", "bin"],
          ...Object.entries(colors).flatMap(([k, v]) => [k, v]),
          colors.unknown,
        ] as unknown as string;
        const width = ["interpolate", ["linear"], ["zoom"], 11, 2.5, 14, 5, 17, 10] as unknown as number;
        const casing = ["interpolate", ["linear"], ["zoom"], 11, 4.5, 14, 8, 17, 14] as unknown as number;

        m.addSource("speeds", { type: "geojson", data: decorate(speeds), promoteId: "segment_id" });
        m.addLayer({
          id: "speeds-casing",
          type: "line",
          source: "speeds",
          layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": theme === "dark" ? "#0f1113" : "#ffffff", "line-width": casing, "line-opacity": 0.9 },
        });
        m.addLayer({
          id: "speeds-estimated",
          type: "line",
          source: "speeds",
          filter: ["==", ["get", "conf"], "estimated"],
          layout: { "line-join": "round" },
          paint: { "line-color": color, "line-width": width, "line-opacity": 0.75, "line-dasharray": [1.2, 1.1] },
        });
        m.addLayer({
          id: "speeds-measured",
          type: "line",
          source: "speeds",
          filter: ["!=", ["get", "conf"], "estimated"],
          layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": color, "line-width": width },
        });
        m.addLayer({
          id: "speeds-selected",
          type: "line",
          source: "speeds",
          filter: ["==", ["get", "segment_id"], ""],
          layout: { "line-cap": "round", "line-join": "round" },
          paint: {
            "line-color": theme === "dark" ? "#ffffff" : "#16191d",
            "line-width": ["interpolate", ["linear"], ["zoom"], 11, 6, 14, 11, 17, 18] as unknown as number,
            "line-opacity": 0.35,
          },
        }, "speeds-casing");

        for (const id of ["speeds-measured", "speeds-estimated"]) {
          m.on("click", id, (e) => {
            const seg = e.features?.[0]?.properties?.segment_id;
            if (typeof seg === "string") handlers.current.onSelectSegment(seg);
          });
          m.on("mouseenter", id, () => (m.getCanvas().style.cursor = "pointer"));
          m.on("mouseleave", id, () => (m.getCanvas().style.cursor = ""));
        }

        // Fit the streets we have.
        const b = new maplibregl.LngLatBounds();
        for (const f of speeds.features) for (const c of f.geometry.coordinates) b.extend(c);
        if (!b.isEmpty()) m.fitBounds(b, { padding: 40, duration: 0, maxZoom: 15 });
        setReady(true);
      });
      m.on("error", (e) => {
        // A basemap tile failing is fine; the map itself failing isn't.
        if (!m.loaded() && String(e.error?.message ?? "").includes("WebGL")) setFailed(true);
      });
    })();
    return () => {
      cancelled = true;
      setReady(false);
      markers.current.forEach((m) => m.remove());
      markers.current = [];
      map?.remove();
      mapRef.current = null;
    };
    // Recreate only on theme change; data updates are handled below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [theme]);

  // New speeds: swap the data in place.
  useEffect(() => {
    const src = ready ? (mapRef.current?.getSource("speeds") as GeoJSONSource | undefined) : undefined;
    src?.setData(decorate(speeds) as never);
  }, [speeds, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!ready || !map) return;
    map.setLayoutProperty("speeds-estimated", "visibility", showEstimated ? "visible" : "none");
  }, [showEstimated, ready]);

  useEffect(() => {
    const map = mapRef.current;
    if (!ready || !map) return;
    map.setFilter("speeds-selected", ["==", ["get", "segment_id"], selectedSegment ?? ""]);
    // Pan to it only if it's off screen (e.g. picked from the table below the map).
    const f = speeds.features.find((x) => x.properties.segment_id === selectedSegment);
    const c = f?.geometry.coordinates[Math.floor(f.geometry.coordinates.length / 2)];
    if (c && !map.getBounds().contains(c)) map.easeTo({ center: c, zoom: Math.max(map.getZoom(), 14) });
    // Speeds refreshing shouldn't move the map, so they're left out on purpose.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedSegment, ready]);

  // Crash markers, numbered by rank.
  useEffect(() => {
    const map = mapRef.current;
    if (!ready || !map) return;
    let live = true;
    import("maplibre-gl").then((maplibregl) => {
      if (!live) return;
      markers.current.forEach((m) => m.remove());
      markers.current = incidents.map((inc, i) => {
        const el = incidentMarker(i + 1, focusIncident?.incident_id === inc.incident_id);
        el.setAttribute("aria-label", `Incident ${i + 1}: ${inc.issue} at ${inc.address}`);
        el.addEventListener("click", (ev) => {
          ev.stopPropagation();
          handlers.current.onSelectIncident(inc.incident_id);
        });
        return new maplibregl.Marker({ element: el }).setLngLat([inc.lon, inc.lat]).addTo(map);
      });
    });
    return () => {
      live = false;
    };
  }, [incidents, ready, focusIncident]);

  useEffect(() => {
    const map = mapRef.current;
    if (!ready || !map || !focusIncident) return;
    map.flyTo({ center: [focusIncident.lon, focusIncident.lat], zoom: Math.max(map.getZoom(), 14.5), speed: 1.4 });
  }, [focusIncident, ready]);

  if (failed) {
    return (
      <div className="map-fallback">
        <p>
          This browser can&rsquo;t draw the map (it needs WebGL). The slowest streets are listed below the map instead.
        </p>
      </div>
    );
  }
  return <div ref={box} style={{ position: "absolute", inset: 0 }} aria-label="Map of street speeds" role="region" />;
}
