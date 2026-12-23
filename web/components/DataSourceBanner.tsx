"use client";

import { useEffect, useState } from "react";
import { dataConfig, type DataSource } from "@/lib/api";

/** Says loudly, on every page, when the numbers on screen are the made-up sample. */
export function DataSourceBanner() {
  const [source, setSource] = useState<DataSource | null>(null);
  useEffect(() => {
    dataConfig().then((c) => setSource(c.source));
  }, []);
  if (source !== "sample") return null;
  return (
    <div className="sample-banner" role="note">
      <div className="inner">
        <strong>Sample data.</strong>
        <span>
          Every number here is made up to show how the site works. It replays a pretend crash on Guadalupe near UT, posted a few minutes ago.
          These are not Ripple&rsquo;s results.
        </span>
      </div>
    </div>
  );
}
