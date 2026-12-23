import { describe, expect, it } from "vitest";
import type { Arrival, ArrivalsResponse } from "@/lib/api-types";
import { differenceFromCapMetro, estimate, etaText, lateText, lateness, upcoming, walkMinutes } from "@/lib/arrivals";

const NOW = Date.parse("2026-12-17T23:16:00Z"); // 5:16 PM in Austin
const at = (min: number) => new Date(NOW + min * 60_000).toISOString();

function arrival(over: Partial<Arrival> = {}): Arrival {
  return {
    trip_id: "t1",
    route_id: "801",
    stop_id: "s1",
    headsign: "Tech Ridge",
    scheduled: at(0),
    ripple: { predicted: at(11), low: at(9), high: at(14) },
    capmetro_predicted: at(4),
    crash_ahead: null,
    ...over,
  };
}

describe("estimate", () => {
  it("shows Ripple's range when its data is fresh (the plan's 9-to-14-minute example)", () => {
    const e = estimate(arrival(), 30, NOW);
    expect(e.source).toBe("ripple");
    expect(e.eta).toEqual({ low: 9, mid: 11, high: 14 });
    expect(lateText(e.late)).toBe("9 to 14 min late");
    expect(etaText(e.eta)).toBe("in 9 to 14 min");
    expect(e.fallback).toBeNull();
  });

  it("shows a single time when the physics model gives no range", () => {
    const e = estimate(arrival({ ripple: { predicted: at(11), low: null, high: null }, model: "physics" }), 30, NOW);
    expect(e.source).toBe("ripple");
    expect(e.hasRange).toBe(false);
    expect(e.eta).toEqual({ low: 11, mid: 11, high: 11 });
    expect(etaText(e.eta)).toBe("in 11 min");
    expect(lateText(e.late)).toBe("11 min late");
  });

  it("falls back to CapMetro when bus data is more than 2 minutes old", () => {
    const e = estimate(arrival(), 121, NOW);
    expect(e.source).toBe("capmetro");
    expect(e.fallback).toBe("stale");
    expect(e.eta).toEqual({ low: 4, mid: 4, high: 4 });
  });

  it("believes the pipeline when it marks the data late", () => {
    expect(estimate(arrival(), 30, NOW, true).fallback).toBe("stale");
  });

  it("still trusts data that is exactly 2 minutes old", () => {
    expect(estimate(arrival(), 120, NOW).source).toBe("ripple");
  });

  it("falls back to the timetable when nobody has a prediction", () => {
    const e = estimate(arrival({ ripple: null, capmetro_predicted: null, scheduled: at(6) }), 5, NOW);
    expect(e.source).toBe("schedule");
    expect(e.fallback).toBe("no-prediction");
    expect(etaText(e.eta)).toBe("in 6 min");
    expect(lateText(e.late)).toBe("on time");
  });

  it("never shows a negative wait, even when the range starts in the past", () => {
    const e = estimate(arrival({ ripple: { predicted: at(1), low: at(-2), high: at(3) } }), 0, NOW);
    expect(e.eta.low).toBe(0);
    expect(etaText(e.eta)).toBe("in up to 3 min");
  });

  it("keeps low ≤ mid ≤ high if the feed sends a lopsided range", () => {
    const e = estimate(arrival({ ripple: { predicted: at(10), low: at(12), high: at(8) } }), 0, NOW);
    expect(e.eta.low).toBeLessThanOrEqual(e.eta.mid);
    expect(e.eta.mid).toBeLessThanOrEqual(e.eta.high);
  });
});

describe("text", () => {
  it.each([
    [{ low: 0, mid: 0, high: 0 }, "Due"],
    [{ low: 7, mid: 7, high: 7 }, "in 7 min"],
  ])("etaText %j → %s", (r, s) => expect(etaText(r)).toBe(s));

  it.each([
    [{ low: -1, mid: 0, high: 1 }, "on time"],
    [{ low: 5, mid: 5, high: 5 }, "5 min late"],
    [{ low: -3, mid: -3, high: -3 }, "3 min early"],
    [{ low: -4, mid: -3, high: -2 }, "2 to 4 min early"],
    [{ low: 0, mid: 2, high: 4 }, "on time to 4 min late"],
    [{ low: -3, mid: -1, high: 1 }, "on time to 3 min early"],
  ])("lateText %j → %s", (r, s) => expect(lateText(r)).toBe(s));

  it("labels lateness by the middle estimate", () => {
    expect(lateness({ low: -5, mid: -3, high: 0 })).toBe("early");
    expect(lateness({ low: 0, mid: 2, high: 4 })).toBe("on-time");
    expect(lateness({ low: 3, mid: 6, high: 9 })).toBe("late");
    expect(lateness({ low: 9, mid: 11, high: 14 })).toBe("very-late");
  });
});

describe("comparisons", () => {
  it("says how much later Ripple expects the bus than CapMetro does", () => {
    expect(differenceFromCapMetro(arrival())).toBe(7);
    expect(differenceFromCapMetro(arrival({ capmetro_predicted: null }))).toBeNull();
  });

  it("turns walking distance into whole minutes, at least one", () => {
    const s = { route_id: "1", stop_id: "x", stop_name: "x", saves_min: 3 };
    expect(walkMinutes({ ...s, walk_m: 160 })).toBe(2);
    expect(walkMinutes({ ...s, walk_m: 20 })).toBe(1);
  });
});

describe("upcoming", () => {
  const res = (arrivals: Arrival[], data_age_s = 20): ArrivalsResponse => ({
    stop_id: "s1",
    stop_name: "Guadalupe & 24th",
    generated_at: at(0),
    data_age_s,
    arrivals,
  });

  it("sorts by expected wait, not by timetable", () => {
    const rows = upcoming(
      res([
        arrival({ trip_id: "late", scheduled: at(1), ripple: { predicted: at(12), low: at(10), high: at(15) } }),
        arrival({ trip_id: "next", scheduled: at(8), ripple: { predicted: at(8), low: at(7), high: at(9) } }),
      ]),
      NOW,
    );
    expect(rows.map((r) => r.arrival.trip_id)).toEqual(["next", "late"]);
  });

  it("drops buses that have already gone", () => {
    const gone = arrival({ trip_id: "gone", ripple: { predicted: at(-6), low: at(-8), high: at(-3) } });
    expect(upcoming(res([gone, arrival()]), NOW).map((r) => r.arrival.trip_id)).toEqual(["t1"]);
  });

  it("uses CapMetro's time to decide what's gone when the data is stale", () => {
    const a = arrival({ ripple: { predicted: at(-6), low: at(-8), high: at(-3) }, capmetro_predicted: at(2) });
    expect(upcoming(res([a], 500), NOW)).toHaveLength(1);
  });
});
