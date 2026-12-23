"use client";

import { api, NotFoundError } from "@/lib/api";
import type { FeedStatus } from "@/lib/api-types";
import { feedName, sortFeeds, uptime } from "@/lib/health";
import { useLoad, useNow } from "@/lib/hooks";
import { formatAge, formatDuration } from "@/lib/time";
import { Alert, Check, Clock } from "@/components/icons";

const CHIP: Record<FeedStatus, { cls: string; label: string; Icon: typeof Check }> = {
  ok: { cls: "chip-good", label: "OK", Icon: Check },
  late: { cls: "chip-warn", label: "Late", Icon: Clock },
  down: { cls: "chip-serious", label: "Down", Icon: Alert },
};

export default function StatusPage() {
  const h = useLoad(() => api.health(), [], 60_000);
  const now = useNow(15_000);
  return (
    <div className="page">
      <div className="page-head">
        <h1>System status</h1>
        <p>
          Whether each data feed Ripple records is arriving on time, and how long ago each model was retrained. When bus
          positions are late, rider pages show CapMetro&rsquo;s estimate instead.
        </p>
      </div>

      {h.error instanceof NotFoundError && (
        <div className="error-box">This data export doesn&rsquo;t include a status report.</div>
      )}
      {h.error && !(h.error instanceof NotFoundError) && (
        <div className="error-box" role="alert">
          Couldn&rsquo;t load the status report.
        </div>
      )}
      {h.loading && !h.data && <div className="skeleton" style={{ height: 220 }} />}

      {h.data && (
        <>
          <div className={`notice ${h.data.overall === "ok" ? "notice-info" : "notice-warn"}`} role="status">
            {h.data.overall === "ok" ? <Check size={18} style={{ color: "var(--good)" }} /> : <Alert size={18} style={{ color: "var(--warn)" }} />}
            <p>
              <strong>{h.data.overall === "ok" ? "All feeds are arriving normally." : "Some feeds are late or down."}</strong>
              Checked {formatAge(Math.max(0, (now - Date.parse(h.data.generated_at)) / 1000))}.
            </p>
          </div>

          <h2 className="section-title">Data feeds</h2>
          <div className="card table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th>Feed</th>
                  <th>Status</th>
                  <th className="num">Newest data</th>
                  <th className="num">Last hour</th>
                  <th className="num">Longest gap</th>
                  <th className="num">Recorded</th>
                </tr>
              </thead>
              <tbody>
                {sortFeeds(h.data.feeds).map((f) => {
                  const c = CHIP[f.status];
                  const up = uptime(f);
                  return (
                    <tr key={f.feed}>
                      <td>
                        {feedName(f.feed)}
                        <div className="tiny muted">every {f.interval_s >= 60 ? formatDuration(f.interval_s / 60) : `${f.interval_s} s`}</div>
                      </td>
                      <td>
                        <span className={`chip ${c.cls}`}>
                          <c.Icon size={13} />
                          {c.label}
                        </span>
                      </td>
                      <td className="num">{f.last_snapshot_age_s === null ? "–" : formatAge(f.last_snapshot_age_s)}</td>
                      <td className="num">
                        {f.snapshots_last_hour}/{f.polls_expected_last_hour}
                        {up !== null && <span className="muted"> ({Math.round(up * 100)}%)</span>}
                      </td>
                      <td className="num">{f.longest_gap_last_hour_s === null ? "–" : `${Math.round(f.longest_gap_last_hour_s)} s`}</td>
                      <td className="num">{f.total_snapshots.toLocaleString("en-US")}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {h.data.models.length > 0 && (
            <>
              <h2 className="section-title">Models</h2>
              <div className="card table-scroll">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Model</th>
                      <th className="num">Last retrained</th>
                    </tr>
                  </thead>
                  <tbody>
                    {h.data.models.map((m) => (
                      <tr key={m.model}>
                        <td>{feedName(m.model)}</td>
                        <td className="num">{m.age_h === null ? "never" : `${formatDuration(m.age_h * 60)} ago`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
