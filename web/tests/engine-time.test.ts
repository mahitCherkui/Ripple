import { describe, expect, it } from "vitest";
import { austinParts, austinUnix } from "@/lib/engine";

describe("austinUnix", () => {
  it("survives both clock changes", () => {
    for (const [date, time] of [["2027-03-14", "07:30"], ["2027-03-14", "01:30"], ["2027-11-07", "05:00"], ["2026-12-23", "09:00"], ["2026-07-01", "00:05"]] as const) {
      expect(austinParts(austinUnix(date, time))).toEqual({ date, time });
    }
  });
});
