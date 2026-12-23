"use client";

import { useId, useMemo, useState } from "react";
import type { Stop } from "@/lib/api-types";
import { nearestStops, searchStops } from "@/lib/search";
import { Locate, Search } from "./icons";

interface Props {
  stops: Stop[];
  onPick: (stop: Stop) => void;
}

/** An accessible combobox: type a street or two, arrow keys to move, Enter to pick. */
export function StopSearch({ stops, onPick }: Props) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [locating, setLocating] = useState<"idle" | "busy" | "denied">("idle");
  const [near, setNear] = useState<(Stop & { distance_m: number })[] | null>(null);
  const listId = useId();

  const results = useMemo(() => (q.trim() ? searchStops(stops, q) : []), [stops, q]);
  const shown = open && results.length > 0;

  const pick = (s: Stop) => {
    setQ("");
    setOpen(false);
    setNear(null);
    onPick(s);
  };

  const locate = () => {
    if (!("geolocation" in navigator)) return setLocating("denied");
    setLocating("busy");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setNear(nearestStops(stops, pos.coords.latitude, pos.coords.longitude));
        setLocating("idle");
      },
      () => setLocating("denied"),
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 60_000 },
    );
  };

  return (
    <div className="search">
      <label htmlFor={`${listId}-input`} className="visually-hidden">
        Find a stop
      </label>
      <div className="search-field">
        <Search size={20} />
        <input
          id={`${listId}-input`}
          role="combobox"
          aria-expanded={shown}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={shown ? `${listId}-${active}` : undefined}
          placeholder="Search a stop or cross street"
          autoComplete="off"
          enterKeyHint="search"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setActive(0);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 120)}
          onKeyDown={(e) => {
            if (!shown) return;
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setActive((a) => Math.min(a + 1, results.length - 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setActive((a) => Math.max(a - 1, 0));
            } else if (e.key === "Enter") {
              e.preventDefault();
              const s = results[active];
              if (s) pick(s);
            } else if (e.key === "Escape") {
              setOpen(false);
            }
          }}
        />
        <button
          type="button"
          className="btn btn-quiet"
          onClick={locate}
          aria-label="Find stops near me"
          title="Find stops near me"
          disabled={locating === "busy"}
        >
          <Locate size={19} />
        </button>
      </div>
      {shown && (
        <ul className="search-list" id={listId} role="listbox" aria-label="Matching stops">
          {results.map((s, i) => (
            <li
              key={s.stop_id}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => pick(s)}
              onMouseEnter={() => setActive(i)}
            >
              <span>{s.stop_name}</span>
              <span className="muted tiny mono">#{s.stop_id}</span>
            </li>
          ))}
        </ul>
      )}
      {open && q.trim() && results.length === 0 && (
        <p className="small muted" role="status">
          No stop matches &ldquo;{q.trim()}&rdquo;. Try a cross street, like &ldquo;Lamar 38th&rdquo;.
        </p>
      )}
      {locating === "denied" && (
        <p className="small muted" role="status">
          Couldn&rsquo;t get your location. Search by street name instead.
        </p>
      )}
      {near && (
        <div className="quick-row" aria-label="Stops near you">
          {near.map((s) => (
            <button key={s.stop_id} type="button" className="btn" onClick={() => pick(s)}>
              {s.stop_name}
              <span className="muted tiny">{Math.round(s.distance_m)} m</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
