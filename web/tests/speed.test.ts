import { describe, expect, it } from "vitest";
import { confidence, confidenceText, mphBelowUsual, segmentLabel, slowdownBin, speedRatio, SLOWDOWN_COLORS } from "@/lib/speed";

describe("slowdown", () => {
  it("compares with the usual speed, not raw mph", () => {
    expect(slowdownBin(speedRatio({ speed_mph: 15, usual_mph: 16 }))).toBe("normal");
    expect(slowdownBin(speedRatio({ speed_mph: 35, usual_mph: 55 }))).toBe("slow");
  });

  it.each([
    [1.2, "normal"],
    [0.85, "normal"],
    [0.84, "slower"],
    [0.7, "slower"],
    [0.6, "slow"],
    [0.45, "very-slow"],
    [0.39, "crawling"],
    [0, "crawling"],
  ])("ratio %d → %s", (r, bin) => expect(slowdownBin(r)).toBe(bin));

  it("says unknown when there's no speed or no usual speed", () => {
    expect(speedRatio({ speed_mph: null, usual_mph: 20 })).toBeNull();
    expect(speedRatio({ speed_mph: 10, usual_mph: 0 })).toBeNull();
    expect(slowdownBin(null)).toBe("unknown");
  });

  it("has a color for every bin in both themes", () => {
    for (const theme of ["light", "dark"] as const) {
      for (const bin of ["normal", "slower", "slow", "very-slow", "crawling", "unknown"] as const) {
        expect(SLOWDOWN_COLORS[theme][bin]).toMatch(/^#[0-9a-f]{6}$/);
      }
    }
  });

  it("reports mph against usual", () => {
    expect(mphBelowUsual({ speed_mph: 12.4, usual_mph: 21 })).toBe(-9);
    expect(mphBelowUsual({ speed_mph: null, usual_mph: 21 })).toBeNull();
  });
});

it("labels segments without a street name by route", () => {
  expect(segmentLabel({ name: "Guadalupe St", route_id: "801", segment_id: "a" })).toBe("Guadalupe St");
  expect(segmentLabel({ route_id: "801", segment_id: "6122:58" })).toBe("Route 801 segment 6122:58");
});

describe("confidence", () => {
  it("separates measured, aging and filled-in streets", () => {
    expect(confidence({ observed: true, minutes_since_last_bus: 3 })).toBe("measured");
    expect(confidence({ observed: true, minutes_since_last_bus: 25 })).toBe("aging");
    expect(confidence({ observed: true, minutes_since_last_bus: null })).toBe("aging");
    expect(confidence({ observed: false, minutes_since_last_bus: 2 })).toBe("estimated");
  });

  it("explains itself in plain words", () => {
    expect(confidenceText({ observed: true, minutes_since_last_bus: 3, n_buses: 1 })).toBe(
      "Measured by 1 bus, last one 3 min ago.",
    );
    expect(confidenceText({ observed: false, minutes_since_last_bus: null, n_buses: 0 })).toMatch(/^Estimated/);
  });
});
