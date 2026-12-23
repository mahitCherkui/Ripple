import type {
  ArrivalsResponse,
  CrashImpactResponse,
  ForecastResponse,
  HealthResponse,
  IncidentsResponse,
  ScoreboardResponse,
  SpeedsCollection,
  Stop,
} from "./api-types";

/**
 * Where the site's data comes from.
 *
 *  - "configured": NEXT_PUBLIC_RIPPLE_DATA_URL points at an export folder or the API.
 *  - "export":     /data/v1, a real pipeline export copied in by `npm run sync-data`
 *                  (picked at build time, so restart `npm run dev` after syncing).
 *  - "sample":     /sample, the made-up data committed with the site. Every page
 *                  says so while this is the source.
 */
export type DataSource = "configured" | "export" | "sample";

export interface DataConfig {
  source: DataSource;
  base: string;
}

const CONFIGURED = process.env.NEXT_PUBLIC_RIPPLE_DATA_URL?.replace(/\/+$/, "");
const HAS_EXPORT = process.env.NEXT_PUBLIC_RIPPLE_HAS_EXPORT === "1";

export function resolveDataConfig(configured: string | undefined, hasExport: boolean): DataConfig {
  if (configured) return { source: "configured", base: configured };
  if (hasExport) return { source: "export", base: "/data/v1" };
  return { source: "sample", base: "/sample" };
}

const CONFIG = resolveDataConfig(CONFIGURED, HAS_EXPORT);

/** Where data comes from. Async so a future version can discover it at runtime. */
export function dataConfig(): Promise<DataConfig> {
  return Promise.resolve(CONFIG);
}

export class NotFoundError extends Error {}

async function getJSON<T>(path: string): Promise<T> {
  const { source, base } = await dataConfig();
  const res = await fetch(`${base}/${path}`, { cache: "no-store" });
  if (res.status === 404) throw new NotFoundError(path);
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  const body = (await res.json()) as T;
  // The sample was generated once; slide its clock to now so it looks live.
  return source === "sample" ? rebaseTimes(body, Date.now()) : body;
}

const enc = encodeURIComponent;

/** The exporter writes forecast files with ':' replaced by '_' ("6122:58" → 6122_58.json). */
export function forecastFile(segmentId: string): string {
  return `forecast/${enc(segmentId.replaceAll(":", "_"))}.json`;
}

export const api = {
  stops: () => getJSON<Stop[]>("stops.json"),
  arrivals: (stopId: string) => getJSON<ArrivalsResponse>(`arrivals/${enc(stopId)}.json`),
  incidents: () => getJSON<IncidentsResponse>("incidents.json"),
  speeds: () => getJSON<SpeedsCollection>("speeds.geojson"),
  forecast: (segmentId: string) => getJSON<ForecastResponse>(forecastFile(segmentId)),
  scoreboard: () => getJSON<ScoreboardResponse>("scoreboard.json"),
  /** Optional: exports without it make this throw NotFoundError. */
  health: () => getJSON<HealthResponse>("health.json"),
  /** Optional, like health. */
  crashImpact: () => getJSON<CrashImpactResponse>("crash_impact.json"),
};

const ISO_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$/;

/**
 * Shifts every ISO timestamp in a sample file by the same amount, so that its
 * `generated_at` becomes `now`. Plain dates (YYYY-MM-DD) are left alone.
 */
export function rebaseTimes<T>(body: T, now: number): T {
  const anchor = findGeneratedAt(body);
  if (anchor === null) return body;
  const shift = now - anchor;
  const walk = (v: unknown): unknown => {
    if (typeof v === "string" && ISO_DATETIME.test(v)) {
      return new Date(Date.parse(v) + shift).toISOString();
    }
    if (Array.isArray(v)) return v.map(walk);
    if (v && typeof v === "object") {
      return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, walk(x)]));
    }
    return v;
  };
  return walk(body) as T;
}

function findGeneratedAt(body: unknown): number | null {
  if (body && typeof body === "object" && !Array.isArray(body)) {
    const o = body as Record<string, unknown>;
    const t = o.generated_at ?? o.issued_at;
    if (typeof t === "string") return Date.parse(t);
  }
  return null;
}
