import { existsSync } from "node:fs";
import type { NextConfig } from "next";

// Static export: the whole site is plain files that any host (S3, GitHub Pages)
// can serve. Data is fetched in the browser from NEXT_PUBLIC_RIPPLE_DATA_URL.
const config: NextConfig = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
  reactStrictMode: true,
  env: {
    // Decided at build time: use a real export if `npm run sync-data` put one in public/data/v1.
    NEXT_PUBLIC_RIPPLE_HAS_EXPORT: existsSync("public/data/v1/stops.json") ? "1" : "",
  },
};

export default config;
