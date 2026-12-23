import type { Stop } from "./api-types";

/** Street-name shorthand riders type, mapped to one spelling. */
const ALIASES: Record<string, string> = {
  and: "&",
  st: "street",
  str: "street",
  ave: "avenue",
  av: "avenue",
  blvd: "boulevard",
  dr: "drive",
  rd: "road",
  ln: "lane",
  pkwy: "parkway",
  hwy: "highway",
  n: "north",
  s: "south",
  e: "east",
  w: "west",
  mlk: "martin luther king",
  ut: "university of texas",
  guad: "guadalupe",
};

export function tokens(text: string): string[] {
  return text
    .toLowerCase()
    .replace(/[@/]/g, " & ")
    .replace(/(\d+)(st|nd|rd|th)\b/g, "$1")
    .replace(/[^a-z0-9&\s]/g, " ")
    .split(/\s+/)
    .filter(Boolean)
    .flatMap((t) => (ALIASES[t] ?? t).split(" "));
}

/**
 * Scores a stop against a query. Every query word must match the start of some
 * word in the stop's name (or its ID exactly). Higher is better; 0 means no match.
 */
export function score(stop: Stop, query: string): number {
  const q = tokens(query).filter((t) => t !== "&");
  if (q.length === 0) return 0;
  if (query.trim() === stop.stop_id) return 1000;
  const name = tokens(stop.stop_name);
  let total = 0;
  for (const t of q) {
    let best = 0;
    for (const w of name) {
      if (w === t) best = Math.max(best, 3);
      else if (w.startsWith(t)) best = Math.max(best, 2);
    }
    if (best === 0) return 0;
    total += best;
  }
  // Prefer shorter names when the match is otherwise equal ("Guadalupe & 24th" over "Guadalupe & 24th Nb Far Side").
  return total + 1 / (1 + name.length);
}

export function searchStops(stops: Stop[], query: string, limit = 8): Stop[] {
  return stops
    .map((s) => ({ s, v: score(s, query) }))
    .filter((x) => x.v > 0)
    .sort((a, b) => b.v - a.v || a.s.stop_name.localeCompare(b.s.stop_name))
    .slice(0, limit)
    .map((x) => x.s);
}

/** Great-circle distance in meters. */
export function distanceM(aLat: number, aLon: number, bLat: number, bLon: number): number {
  const R = 6_371_000;
  const rad = Math.PI / 180;
  const dLat = (bLat - aLat) * rad;
  const dLon = (bLon - aLon) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(aLat * rad) * Math.cos(bLat * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}

export function nearestStops(stops: Stop[], lat: number, lon: number, limit = 5): (Stop & { distance_m: number })[] {
  return stops
    .map((s) => ({ ...s, distance_m: distanceM(lat, lon, s.lat, s.lon) }))
    .sort((a, b) => a.distance_m - b.distance_m)
    .slice(0, limit);
}
