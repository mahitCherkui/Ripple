import { describe, expect, it } from "vitest";
import type { Incident } from "@/lib/api-types";
import { forecastFile, rebaseTimes, resolveDataConfig } from "@/lib/api";
import { busMinutesText, clearText, delayUnit, rankIncidents, riderDelayText, tidy } from "@/lib/incidents";
import type { MeasuredImpact } from "@/lib/api-types";
import { formatAge, formatClock, formatDuration, formatSeconds } from "@/lib/time";

const inc = (id: string, delay: number | null, published: string): Incident => ({
  incident_id: id,
  issue: "COLLISION",
  category: "crash",
  lat: 30.28,
  lon: -97.74,
  address: "Guadalupe St & W 24th St",
  published,
  status: "ACTIVE",
  expected_clear: { median_min: 35, low_min: 20, high_min: 60 },
  rider_delay_min: delay,
});

describe("incidents", () => {
  it("ranks by rider delay, then unestimated ones newest first", () => {
    const ranked = rankIncidents([
      inc("a", null, "2026-12-17T22:00:00Z"),
      inc("b", 300, "2026-12-17T21:00:00Z"),
      inc("c", 1200, "2026-12-17T20:00:00Z"),
      inc("d", null, "2026-12-17T22:30:00Z"),
    ]);
    expect(ranked.map((i) => i.incident_id)).toEqual(["c", "b", "d", "a"]);
  });

  it("ranks by measured bus-minutes when no rider delay exists, never mixing units", () => {
    const list = [inc("a", null, "2026-12-17T22:00:00Z"), inc("b", null, "2026-12-17T21:00:00Z"), inc("c", null, "2026-12-17T23:00:00Z")];
    const impact = (id: string, v: number): MeasuredImpact => ({
      incident_id: id, issue: "x", address: "x", start: "2026-12-17T21:00:00Z", end: null, segments_near: 3,
      status: "measured", bus_minutes_lost: v, range: [v / 2, v * 2], segments: [],
    });
    const impacts = new Map([["a", impact("a", 50)], ["b", impact("b", 400)]]);
    expect(delayUnit(list)).toBe("bus");
    expect(rankIncidents(list, impacts).map((i) => i.incident_id)).toEqual(["b", "a", "c"]);
    // As soon as any rider delay exists, rider delay ranks and bus-minutes are ignored.
    const withRider = [...list, inc("d", 10, "2026-12-17T20:00:00Z")];
    expect(delayUnit(withRider)).toBe("rider");
    expect(rankIncidents(withRider, impacts)[0]!.incident_id).toBe("d");
  });

  it("words bus-minutes honestly when the range reaches zero", () => {
    const m = (v: number, r: [number, number]): MeasuredImpact => ({
      incident_id: "a", issue: "x", address: "x", start: "2026-12-17T21:00:00Z", end: null, segments_near: 3,
      status: "measured", bus_minutes_lost: v, range: r, segments: [],
    });
    expect(busMinutesText(m(340, [120, 560]))).toBe("about 340 bus-minutes lost (likely 120–560)");
    expect(busMinutesText(m(40, [-15, 90]))).toBe("about 40 bus-minutes lost, not clearly above normal variation");
  });

  it("counts down the clear-time range from when the crash was posted", () => {
    const i = inc("a", 1, "2026-12-17T23:00:00Z");
    expect(clearText(i, Date.parse("2026-12-17T23:05:00Z"))).toBe("Likely clear in 15 min to 55 min");
    expect(clearText(i, Date.parse("2026-12-17T23:30:00Z"))).toBe("Could clear any time, likely within 30 min");
    expect(clearText(i, Date.parse("2026-12-18T01:00:00Z"))).toBe("Taking longer than usual to clear");
    expect(clearText({ ...i, expected_clear: null }, 0)).toBe("Clear time not estimated yet");
  });

  it("phrases rider delay", () => {
    expect(riderDelayText(null)).toBe("Delay not estimated yet");
    expect(riderDelayText(450)).toBe("about 450 rider-minutes of delay");
    expect(riderDelayText(1500)).toBe("about 25 rider-hours of delay");
  });

  it("tidies the city's capitals", () => {
    expect(tidy("TRAFFIC_HAZARD")).toBe("Traffic hazard");
    expect(tidy("  Crash Urgent ")).toBe("Crash urgent");
  });
});

describe("time", () => {
  it("shows Austin time", () => {
    expect(formatClock("2026-12-17T23:16:00Z")).toBe("5:16 PM");
    expect(formatClock("2026-07-01T22:00:00Z")).toBe("5:00 PM"); // daylight time
  });

  it("formats ages and durations", () => {
    expect(formatAge(4)).toBe("just now");
    expect(formatAge(45)).toBe("45 s ago");
    expect(formatAge(200)).toBe("3 min ago");
    expect(formatDuration(45)).toBe("45 min");
    expect(formatDuration(70)).toBe("1 h 10 min");
    expect(formatSeconds(42)).toBe("42 s");
    expect(formatSeconds(150)).toBe("2 min 30 s");
    expect(formatSeconds(-90)).toBe("-1 min 30 s");
  });
});

it("names forecast files the way the exporter does", () => {
  expect(forecastFile("6122:58")).toBe("forecast/6122_58.json");
  expect(forecastFile("SEG0001")).toBe("forecast/SEG0001.json");
});

describe("data source", () => {
  it("prefers a configured URL, then a synced export, then the sample", () => {
    expect(resolveDataConfig("https://api.example/v1", true)).toEqual({ source: "configured", base: "https://api.example/v1" });
    expect(resolveDataConfig(undefined, true)).toEqual({ source: "export", base: "/data/v1" });
    expect(resolveDataConfig("", false)).toEqual({ source: "sample", base: "/sample" });
  });
});

describe("rebaseTimes", () => {
  it("slides every timestamp so generated_at becomes now, and leaves dates alone", () => {
    const body = {
      generated_at: "2026-01-01T00:00:00Z",
      arrivals: [{ scheduled: "2026-01-01T00:10:00.000Z", date: "2026-01-01", n: 3 }],
    };
    const out = rebaseTimes(body, Date.parse("2026-12-17T12:00:00Z"));
    expect(out.generated_at).toBe("2026-12-17T12:00:00.000Z");
    expect(out.arrivals[0]).toEqual({ scheduled: "2026-12-17T12:10:00.000Z", date: "2026-01-01", n: 3 });
  });

  it("leaves files without an anchor time untouched", () => {
    const stops = [{ stop_id: "1" }];
    expect(rebaseTimes(stops, 0)).toBe(stops);
  });
});
