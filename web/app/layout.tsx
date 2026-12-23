import type { Metadata, Viewport } from "next";
import "./globals.css";
import { DataSourceBanner } from "@/components/DataSourceBanner";
import { SiteHeader } from "@/components/SiteHeader";

export const metadata: Metadata = {
  title: { default: "Ripple: will my bus be late?", template: "%s · Ripple" },
  description:
    "When a crash is reported in Austin, Ripple predicts which streets will slow down, how late each bus will be, and when things return to normal.",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f6f7f5" },
    { media: "(prefers-color-scheme: dark)", color: "#0f1113" },
  ],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip-link">
          Skip to content
        </a>
        <SiteHeader />
        <DataSourceBanner />
        <main id="main">{children}</main>
        <footer className="site-footer">
          <div className="inner">
            <p>
              <strong>Ripple&rsquo;s predictions are estimates.</strong> They don&rsquo;t come from CapMetro or the City of
              Austin, and you shouldn&rsquo;t use them in an emergency.
            </p>
            <p>
              Data: CapMetro open data, City of Austin real-time traffic reports, OpenStreetMap contributors. Ripple is an
              independent student project, not affiliated with or endorsed by CapMetro.
            </p>
            <p>
              <a href="/status/">System status</a> · <a href="/about/">How it works</a>
            </p>
          </div>
        </footer>
      </body>
    </html>
  );
}
