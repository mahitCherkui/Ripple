import { describe, expect, it } from "vitest";
import type { ScoreboardResponse } from "@/lib/api-types";
import { biasText, coverageVerdict, improvementText, summarize } from "@/lib/scoreboard";

const sb = (days: ScoreboardResponse["days"]): ScoreboardResponse => ({
  generated_at: "2026-12-17T23:00:00Z",
  by_horizon: [],
  days,
  coverage_80: null,
  note: "",
});

describe("summarize", () => {
  it("weights days by number of trips", () => {
    const s = summarize(
      sb([
        { date: "2026-12-01", n: 300, capmetro_mae_s: 100, ripple_mae_s: 80 },
        { date: "2026-12-02", n: 100, capmetro_mae_s: 200, ripple_mae_s: 220 },
      ]),
    );
    expect(s.n).toBe(400);
    expect(s.capmetroMae).toBe(125);
    expect(s.rippleMae).toBe(115);
    expect(s.improvementPct).toBeCloseTo(8);
    expect(s.rippleWins).toBe(1);
    expect(s.daysCompared).toBe(2);
    expect(s.losses.map((d) => d.date)).toEqual(["2026-12-02"]);
  });

  it("compares only on days where both were scored", () => {
    const s = summarize(
      sb([
        { date: "2026-12-01", n: 100, capmetro_mae_s: 100, ripple_mae_s: 90 },
        { date: "2026-12-02", n: 100, capmetro_mae_s: 500, ripple_mae_s: null },
      ]),
    );
    expect(s.capmetroMae).toBe(300);
    expect(s.improvementPct).toBeCloseTo(10);
  });

  it("handles a scoreboard with no Ripple scores yet", () => {
    const s = summarize(sb([{ date: "2026-12-01", n: 50, capmetro_mae_s: 90, ripple_mae_s: null }]));
    expect(s.rippleMae).toBeNull();
    expect(s.improvementPct).toBeNull();
    expect(s.daysCompared).toBe(0);
  });

  it("handles an empty scoreboard", () => {
    const s = summarize(sb([]));
    expect(s.n).toBe(0);
    expect(s.capmetroMae).toBe(0);
  });
});

describe("coverage", () => {
  it.each([
    [0.8, "in-target"],
    [0.77, "in-target"],
    [0.83, "in-target"],
    [0.7, "too-narrow"],
    [0.9, "too-wide"],
    [null, "unknown"],
  ])("%s → %s", (c, v) => expect(coverageVerdict(c)).toBe(v));
});

it("phrases improvement both ways", () => {
  expect(improvementText(18.2)).toBe("18% lower error");
  expect(improvementText(-6)).toBe("6% higher error");
  expect(improvementText(0.2)).toBe("about the same error");
});

it("reads bias as predicted − actual (negative = buses later than CapMetro said)", () => {
  expect(biasText(-94)).toBe("buses come 1 min 34 s later than CapMetro says, on average");
  expect(biasText(30)).toBe("buses come 30 s earlier than CapMetro says, on average");
  expect(biasText(3)).toBe("CapMetro shows no lean either way");
});
