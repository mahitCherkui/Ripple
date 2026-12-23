import { describe, expect, it } from "vitest";
import type { FeedHealth } from "@/lib/api-types";
import { feedName, sortFeeds, uptime } from "@/lib/health";

const feed = (o: Partial<FeedHealth>): FeedHealth => ({
  feed: "x",
  interval_s: 15,
  last_snapshot_age_s: 5,
  snapshots_last_hour: 240,
  polls_expected_last_hour: 240,
  longest_gap_last_hour_s: 30,
  total_snapshots: 1000,
  status: "ok",
  ...o,
});

describe("health", () => {
  it("names feeds for people", () => {
    expect(feedName("vehicle_positions")).toBe("Bus positions");
    expect(feedName("some_new_feed")).toBe("Some new feed");
  });

  it("computes uptime, capped at 100%", () => {
    expect(uptime(feed({ snapshots_last_hour: 120 }))).toBe(0.5);
    expect(uptime(feed({ snapshots_last_hour: 260 }))).toBe(1);
    expect(uptime(feed({ polls_expected_last_hour: 0 }))).toBeNull();
  });

  it("puts problems first", () => {
    const order = sortFeeds([feed({ feed: "a" }), feed({ feed: "b", status: "down" }), feed({ feed: "c", status: "late" })]);
    expect(order.map((f) => f.feed)).toEqual(["b", "c", "a"]);
  });
});
