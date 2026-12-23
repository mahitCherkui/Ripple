import { describe, expect, it } from "vitest";
import type { Stop } from "@/lib/api-types";
import { distanceM, nearestStops, searchStops, tokens } from "@/lib/search";

const stops: Stop[] = [
  { stop_id: "1", stop_name: "Guadalupe & 24th St", lat: 30.2875, lon: -97.7418 },
  { stop_id: "2", stop_name: "Guadalupe & 24th Nb Far Side", lat: 30.2878, lon: -97.7417 },
  { stop_id: "3", stop_name: "N Lamar Blvd & 38th", lat: 30.305, lon: -97.7445 },
  { stop_id: "4", stop_name: "Martin Luther King Jr Blvd & Red River", lat: 30.282, lon: -97.733 },
  { stop_id: "5", stop_name: "Congress Ave & 6th", lat: 30.2683, lon: -97.7428 },
];

describe("tokens", () => {
  it("normalizes the way riders type street names", () => {
    expect(tokens("Guadalupe/24th St.")).toEqual(["guadalupe", "&", "24", "street"]);
    expect(tokens("MLK and Red River")).toEqual(["martin", "luther", "king", "&", "red", "river"]);
  });
});

describe("searchStops", () => {
  const ids = (q: string) => searchStops(stops, q).map((s) => s.stop_id);

  it("matches word prefixes in any order", () => {
    expect(ids("24th guad")).toEqual(["1", "2"]);
    expect(ids("guad 24")).toEqual(["1", "2"]);
  });

  it("understands common shorthand", () => {
    expect(ids("mlk red")).toEqual(["4"]);
    expect(ids("lamar blvd 38")).toEqual(["3"]);
    expect(ids("congress and 6th")).toEqual(["5"]);
  });

  it("requires every word to match", () => {
    expect(ids("guadalupe 38")).toEqual([]);
    expect(ids("")).toEqual([]);
  });

  it("finds a stop by its exact ID", () => {
    expect(ids("3")).toEqual(["3"]);
  });
});

describe("distance", () => {
  it("is about right across a few UT blocks", () => {
    const d = distanceM(30.2875, -97.7418, 30.305, -97.7445);
    expect(d).toBeGreaterThan(1900);
    expect(d).toBeLessThan(2000);
  });

  it("lists the nearest stops first", () => {
    expect(nearestStops(stops, 30.2876, -97.7418, 2).map((s) => s.stop_id)).toEqual(["1", "2"]);
  });
});
