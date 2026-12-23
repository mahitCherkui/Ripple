"use client";

import "maplibre-gl/dist/maplibre-gl.css";
import type { FeatureCollection } from "geojson";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { GeoJSONSource, Map as MlMap, Marker, StyleSpecification } from "maplibre-gl";
import type { LateBand, NetRoute } from "@/lib/engine";

export interface Dot {
  id: string;
  lon: number;
  lat: number;
  band: LateBand;
  /** drawn hollow: a bus that was lost */
  gone?: boolean;
  label?: string;
}
export interface Pin {
  lon: number;
  lat: number;
  text: string;
}
interface Props {
  routes?: NetRoute[];
  dots?: Dot[];
  cells?: [number, number, number][];
  cellM?: number;
  paths?: { route: string; line: [number, number][] }[];
  pins?: Pin[];
  circle?: { lon: number; lat: number; radius: number } | null;
  selected?: string | null;
  onPick?: (lon: number, lat: number) => void;
  onDot?: (id: string) => void;
  label: string;
}

type Four = [string, string, string, string];
export const LATE: Record<"light" | "dark", Four> = {
  light: ["#1f6fd1", "#c98500", "#d9480f", "#9c1c1c"],
  dark: ["#4c9bf0", "#f2b33d", "#f0804c", "#ff6b6b"],
};
/** One hue, dark near and light far: how many minutes away a place is. */
export const REACH: Record<"light" | "dark", [...Four, string]> = {
  light: ["#0d4a94", "#1f6fd1", "#5b98e2", "#97bfee", "#cbdff6"],
  dark: ["#d3e6fd", "#94c2f8", "#4c9bf0", "#2a66ad", "#1d4170"],
};

const TILES = {
  light: "https://tiles.openfreemap.org/styles/positron",
  dark: "https://tiles.openfreemap.org/styles/dark",
};

function subscribe(cb: () => void) {
  const q = window.matchMedia("(prefers-color-scheme: dark)");
  q.addEventListener("change", cb);
  return () => q.removeEventListener("change", cb);
}
export function useTheme(): "light" | "dark" {
  return useSyncExternalStore(
    subscribe,
    () => (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"),
    () => "light",
  );
}

async function style(theme: "light" | "dark"): Promise<string | StyleSpecification> {
  try {
    const res = await fetch(TILES[theme], { method: "HEAD", signal: AbortSignal.timeout(4000) });
    if (res.ok) return TILES[theme];
  } catch {
    // offline: routes and buses still draw on a plain background
  }
  return {
    version: 8,
    sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": theme === "dark" ? "#1f2328" : "#f2f3f0" } }],
  };
}

const none: FeatureCollection = { type: "FeatureCollection", features: [] };

function ring(lon: number, lat: number, m: number, n = 48): [number, number][] {
  const dy = m / 111320;
  const dx = dy / Math.cos((lat * Math.PI) / 180);
  return Array.from({ length: n + 1 }, (_, i) => {
    const a = (i / n) * 2 * Math.PI;
    return [lon + dx * Math.cos(a), lat + dy * Math.sin(a)];
  });
}

export default function EngineMap(props: Props) {
  const theme = useTheme();
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<MlMap | null>(null);
  const pins = useRef<Marker[]>([]);
  const [ready, setReady] = useState(0);
  const [failed, setFailed] = useState(false);
  const { onPick, onDot, routes, dots, cells, cellM = 250, paths, circle, selected } = props;
  const on = useRef({ onPick, onDot });
  useEffect(() => {
    on.current = { onPick, onDot };
  });

  useEffect(() => {
    let dead = false;
    let m: MlMap | null = null;
    (async () => {
      const [ml, s] = await Promise.all([import("maplibre-gl"), style(theme)]);
      if (dead || !box.current) return;
      ml.setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");
      try {
        m = new ml.Map({ container: box.current, style: s, center: [-97.7405, 30.2805], zoom: 10.8, attributionControl: { compact: true } });
      } catch {
        setFailed(true);
        return;
      }
      map.current = m;
      m.addControl(new ml.NavigationControl({ showCompass: false }), "top-right");
      m.on("style.load", () => {
        if (dead || !m) return;
        for (const id of ["cells", "routes", "circle", "paths", "dots"]) m.addSource(id, { type: "geojson", data: none });
        const r = REACH[theme];
        m.addLayer({
          id: "cells", type: "fill", source: "cells",
          paint: {
            "fill-color": ["step", ["get", "min"], r[0], 10.01, r[1], 20.01, r[2], 30.01, r[3], 45.01, r[4]],
            "fill-opacity": 0.62, "fill-antialias": false,
          },
        });
        m.addLayer({
          id: "routes", type: "line", source: "routes",
          paint: { "line-color": theme === "dark" ? "#59616b" : "#a9afb6", "line-width": 1.2, "line-opacity": 0.7 },
        });
        const red = theme === "dark" ? "#f0804c" : "#c2401a";
        m.addLayer({ id: "circle", type: "fill", source: "circle", paint: { "fill-color": red, "fill-opacity": 0.16 } });
        m.addLayer({ id: "circle-edge", type: "line", source: "circle", paint: { "line-color": red, "line-width": 2 } });
        m.addLayer({
          id: "paths", type: "line", source: "paths", layout: { "line-cap": "round", "line-join": "round" },
          paint: { "line-color": LATE[theme][0], "line-width": 5 },
        });
        const c = LATE[theme];
        m.addLayer({
          id: "dots", type: "circle", source: "dots",
          paint: {
            // later buses are larger too, so color is not the only sign
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, ["+", 2.5, ["get", "band"]], 14, ["+", 6, ["*", 2, ["get", "band"]]]],
            "circle-color": ["case", ["get", "gone"], "rgba(0,0,0,0)", ["match", ["get", "band"], 1, c[1], 2, c[2], 3, c[3], c[0]]],
            "circle-stroke-width": ["case", ["get", "sel"], 4, ["get", "gone"], 2, 1.2],
            "circle-stroke-color": ["case", ["get", "sel"], theme === "dark" ? "#fff" : "#16191d", ["get", "gone"], c[3], theme === "dark" ? "#181b1f" : "#fff"],
          },
        });
        m.on("click", (e) => {
          const hit = m!.queryRenderedFeatures([[e.point.x - 6, e.point.y - 6], [e.point.x + 6, e.point.y + 6]], { layers: ["dots"] })[0];
          if (hit && on.current.onDot) on.current.onDot(String(hit.properties.id));
          else on.current.onPick?.(e.lngLat.lng, e.lngLat.lat);
        });
        m.on("mousemove", "dots", () => (m!.getCanvas().style.cursor = "pointer"));
        m.on("mouseleave", "dots", () => (m!.getCanvas().style.cursor = ""));
        setReady((n) => n + 1);
      });
    })();
    return () => {
      dead = true;
      m?.remove();
      map.current = null;
      setReady(0);
    };
  }, [theme]);

  const put = (id: string, data: FeatureCollection) => (map.current?.getSource(id) as GeoJSONSource | undefined)?.setData(data);

  useEffect(() => {
    if (!ready) return;
    put("routes", { type: "FeatureCollection", features: (routes ?? []).flatMap((r) => r.lines.map((l) => ({ type: "Feature" as const, properties: { id: r.id }, geometry: { type: "LineString" as const, coordinates: l } }))) });
  }, [ready, routes]);
  useEffect(() => {
    if (!ready) return;
    put("dots", { type: "FeatureCollection", features: (dots ?? []).map((d) => ({ type: "Feature", properties: { id: d.id, band: d.band, gone: !!d.gone, sel: d.id === selected }, geometry: { type: "Point", coordinates: [d.lon, d.lat] } })) });
  }, [ready, dots, selected]);
  useEffect(() => {
    if (!ready) return;
    const dy = cellM / 111320 / 2;
    put("cells", {
      type: "FeatureCollection",
      features: (cells ?? []).map(([x, y, min]) => {
        const dx = dy / Math.cos((30.27 * Math.PI) / 180);
        return { type: "Feature", properties: { min }, geometry: { type: "Polygon", coordinates: [[[x - dx, y - dy], [x + dx, y - dy], [x + dx, y + dy], [x - dx, y + dy], [x - dx, y - dy]]] } };
      }),
    });
  }, [ready, cells, cellM]);
  useEffect(() => {
    if (!ready) return;
    put("paths", { type: "FeatureCollection", features: (paths ?? []).map((p) => ({ type: "Feature", properties: { route: p.route }, geometry: { type: "LineString", coordinates: p.line } })) });
    const pts = (paths ?? []).flatMap((p) => p.line);
    if (pts.length > 1) {
      const xs = pts.map((p) => p[0]);
      const ys = pts.map((p) => p[1]);
      map.current?.fitBounds([[Math.min(...xs), Math.min(...ys)], [Math.max(...xs), Math.max(...ys)]], { padding: 60, maxZoom: 14, duration: 500 });
    }
  }, [ready, paths]);
  const [cx, cy, cr] = [circle?.lon, circle?.lat, circle?.radius];
  useEffect(() => {
    if (!ready) return;
    put("circle", cx === undefined || cy === undefined || !cr ? none : { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [ring(cx, cy, cr)] } }] });
  }, [ready, cx, cy, cr]);
  const pinKey = JSON.stringify(props.pins ?? []);
  useEffect(() => {
    if (!ready || !map.current) return;
    let off = false;
    import("maplibre-gl").then((ml) => {
      if (off || !map.current) return;
      pins.current = (JSON.parse(pinKey) as Pin[]).map((p) => {
        const el = document.createElement("div");
        el.className = "map-pin";
        el.textContent = p.text;
        return new ml.Marker({ element: el }).setLngLat([p.lon, p.lat]).addTo(map.current!);
      });
    });
    return () => {
      off = true;
      pins.current.forEach((p) => p.remove());
      pins.current = [];
    };
  }, [ready, pinKey]);

  if (failed) return <div className="map-fallback">This browser can&rsquo;t draw the map. The results beside it still work.</div>;
  return <div ref={box} role="region" aria-label={props.label} style={{ position: "absolute", inset: 0 }} />;
}

export function LateLegend({ added = false }: { added?: boolean }) {
  const c = LATE[useTheme()];
  const words = added ? ["Little change", "2–5 min added", "5–10 min", "Over 10 min"] : ["On time", "2–5 min late", "5–10 min", "Over 10 min"];
  return (
    <div className="map-key" aria-label="Bus colors">
      {words.map((w, i) => (
        <span key={w}>
          <i style={{ background: c[i], width: 8 + i * 2, height: 8 + i * 2, borderRadius: "50%" }} /> {w}
        </span>
      ))}
      {added && (
        <span>
          <i style={{ border: `2px solid ${c[3]}`, width: 11, height: 11, borderRadius: "50%" }} /> Trip lost
        </span>
      )}
    </div>
  );
}

export function ReachLegend() {
  const c = REACH[useTheme()];
  return (
    <div className="map-key" aria-label="Travel time colors">
      {["10 min", "20", "30", "45", "60"].map((w, i) => (
        <span key={w}>
          <i style={{ background: c[i], width: 14, height: 11, borderRadius: 3 }} /> {w}
        </span>
      ))}
    </div>
  );
}
