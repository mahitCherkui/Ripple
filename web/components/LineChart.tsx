"use client";

import { useEffect, useMemo, useRef, useState } from "react";

export interface Series {
  key: string;
  label: string;
  color: string; // a CSS color or var()
  values: (number | null)[];
}

interface Props {
  /** One label per x position, e.g. dates. */
  x: string[];
  series: Series[];
  formatY: (v: number) => string;
  formatX?: (x: string) => string;
  /** A shaded horizontal band, such as a target range. */
  band?: { low: number; high: number; label: string };
  height?: number;
  yMin?: number;
  ariaLabel: string;
}

const PAD = { top: 12, right: 92, bottom: 26, left: 46 };

function niceTicks(lo: number, hi: number, count = 4): number[] {
  const span = hi - lo || 1;
  const raw = span / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= count) ?? mag * 10;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(Number(v.toFixed(6)));
  return out;
}

/**
 * A plain SVG line chart: one y axis, 2px lines, hairline grid, series named at
 * their line ends, and a crosshair with a tooltip on hover or keyboard focus.
 */
export function LineChart({ x, series, formatY, formatX = (s) => s, band, height = 240, yMin, ariaLabel }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => e && setWidth(Math.max(280, e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const { lo, hi, ticks } = useMemo(() => {
    const vals = series.flatMap((s) => s.values.filter((v): v is number => v !== null));
    if (band) vals.push(band.low, band.high);
    let l = Math.min(...vals);
    let h = Math.max(...vals);
    const pad = (h - l) * 0.12 || 1;
    l = yMin ?? Math.max(0, l - pad);
    h = h + pad;
    const t = niceTicks(l, h);
    return { lo: Math.min(l, t[0] ?? l), hi: Math.max(h, t[t.length - 1] ?? h), ticks: t };
  }, [series, band, yMin]);

  const narrow = width < 480;
  const padRight = narrow ? 12 : PAD.right;
  const iw = width - PAD.left - padRight;
  const ih = height - PAD.top - PAD.bottom;
  const sx = (i: number) => PAD.left + (x.length <= 1 ? iw / 2 : (i / (x.length - 1)) * iw);
  const sy = (v: number) => PAD.top + ih - ((v - lo) / (hi - lo || 1)) * ih;

  const paths = series.map((s) => {
    let d = "";
    let pen = false;
    s.values.forEach((v, i) => {
      if (v === null) {
        pen = false;
        return;
      }
      d += `${pen ? "L" : "M"}${sx(i).toFixed(1)},${sy(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  });

  // End labels, nudged apart so they never collide.
  const ends = series
    .map((s) => {
      let i = s.values.length - 1;
      while (i >= 0 && s.values[i] === null) i--;
      const v = i >= 0 ? s.values[i] : null;
      return { s, y: v === null || v === undefined ? null : sy(v) };
    })
    .filter((e): e is { s: Series; y: number } => e.y !== null)
    .sort((a, b) => a.y - b.y);
  for (let k = 1; k < ends.length; k++) {
    const prev = ends[k - 1]!;
    const cur = ends[k]!;
    if (cur.y - prev.y < 16) cur.y = prev.y + 16;
  }

  const xStep = Math.max(1, Math.ceil(x.length / (narrow ? 4 : 7)));
  const onMove = (clientX: number) => {
    const el = wrap.current;
    if (!el || x.length === 0) return;
    const px = clientX - el.getBoundingClientRect().left;
    const i = Math.round(((px - PAD.left) / iw) * (x.length - 1));
    setHover(Math.max(0, Math.min(x.length - 1, i)));
  };

  return (
    <div className="chart" ref={wrap}>
      <svg
        height={height}
        role="img"
        aria-label={ariaLabel}
        tabIndex={0}
        onMouseMove={(e) => onMove(e.clientX)}
        onMouseLeave={() => setHover(null)}
        onTouchStart={(e) => e.touches[0] && onMove(e.touches[0].clientX)}
        onTouchMove={(e) => e.touches[0] && onMove(e.touches[0].clientX)}
        onFocus={() => setHover((h) => h ?? x.length - 1)}
        onBlur={() => setHover(null)}
        onKeyDown={(e) => {
          if (e.key === "ArrowLeft") setHover((h) => Math.max(0, (h ?? x.length) - 1));
          if (e.key === "ArrowRight") setHover((h) => Math.min(x.length - 1, (h ?? -1) + 1));
        }}
        style={{ outline: "none" }}
      >
        {band && (
          <g>
            <rect
              x={PAD.left}
              width={iw}
              y={sy(band.high)}
              height={Math.max(1, sy(band.low) - sy(band.high))}
              fill="var(--good)"
              opacity="0.1"
            />
            <text x={PAD.left + 6} y={sy(band.high) + 13} style={{ fill: "var(--good-ink)" }}>
              {band.label}
            </text>
          </g>
        )}
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.left} x2={PAD.left + iw} y1={sy(t)} y2={sy(t)} stroke="var(--grid)" strokeWidth="1" />
            <text x={PAD.left - 8} y={sy(t) + 4} textAnchor="end">
              {formatY(t)}
            </text>
          </g>
        ))}
        <line x1={PAD.left} x2={PAD.left + iw} y1={PAD.top + ih} y2={PAD.top + ih} stroke="var(--axis)" strokeWidth="1" />
        {x.map((label, i) =>
          i % xStep === 0 || i === x.length - 1 ? (
            <text key={label} x={sx(i)} y={height - 6} textAnchor={i === 0 ? "start" : i === x.length - 1 ? "end" : "middle"}>
              {formatX(label)}
            </text>
          ) : null,
        )}
        {paths.map((d, k) => (
          <path key={series[k]!.key} d={d} fill="none" stroke={series[k]!.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
        ))}
        {!narrow &&
          ends.map(({ s, y }) => (
            <text key={s.key} x={PAD.left + iw + 8} y={y + 4} className="label-strong">
              {s.label}
            </text>
          ))}
        {hover !== null && (
          <g pointerEvents="none">
            <line x1={sx(hover)} x2={sx(hover)} y1={PAD.top} y2={PAD.top + ih} stroke="var(--axis)" strokeWidth="1" />
            {series.map((s) => {
              const v = s.values[hover];
              return v === null || v === undefined ? null : (
                <circle key={s.key} cx={sx(hover)} cy={sy(v)} r="4.5" fill={s.color} stroke="var(--surface)" strokeWidth="2" />
              );
            })}
          </g>
        )}
        {/* A wide invisible target so hovering anywhere in the plot works. */}
        <rect x={PAD.left} y={PAD.top} width={iw} height={ih} fill="transparent" />
      </svg>
      {hover !== null && x[hover] !== undefined && (
        <div
          className="tooltip"
          style={{
            left: Math.min(Math.max(sx(hover) + 12, 0), width - 170),
            top: PAD.top,
          }}
          role="status"
        >
          <div className="t-title">{formatX(x[hover]!)}</div>
          {series.map((s) => {
            const v = s.values[hover];
            return (
              <div className="t-row" key={s.key}>
                <span>
                  <i className="series-key" style={{ background: s.color }} />
                  {s.label}
                </span>
                <strong>{v === null || v === undefined ? "–" : formatY(v)}</strong>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
