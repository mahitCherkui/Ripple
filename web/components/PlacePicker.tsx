"use client";

import { useId, useMemo, useState } from "react";
import type { NetStop, Place } from "@/lib/engine";

/** Type a stop name and use the arrow keys, or click the map while this field is waiting for a place. */
export function PlacePicker({ label, value, stops, active, onActivate, onChange }: {
  label: string;
  value: Place | null;
  stops: NetStop[];
  active: boolean;
  onActivate: () => void;
  onChange: (p: Place | null) => void;
}) {
  const id = useId();
  const [text, setText] = useState<string | null>(null);
  const [at, setAt] = useState(0);
  const words = useMemo(() => (text ?? "").toLowerCase().split(/\s+/).filter(Boolean), [text]);
  const found = useMemo(
    () => (words.length ? stops.filter((s) => words.every((w) => s.name.toLowerCase().includes(w) || s.id === w)).slice(0, 6) : []),
    [words, stops],
  );
  const open = words.length > 0;
  const pick = (s: NetStop) => {
    onChange(s);
    setText(null);
  };
  return (
    <div className={`place${active ? " place-active" : ""}`}>
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        role="combobox"
        aria-expanded={open && found.length > 0}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-activedescendant={open && found[at] ? `${id}-${at}` : undefined}
        autoComplete="off"
        placeholder={active ? "Search a stop, or click the map" : "Search a stop"}
        value={text ?? value?.name ?? ""}
        onFocus={onActivate}
        onChange={(e) => {
          setText(e.target.value);
          setAt(0);
        }}
        onBlur={() => setText(null)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setText(null);
          if (e.key === "Enter" && text !== null) e.preventDefault(); // never plan with the old place
          if (!found.length) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setAt((at + (e.key === "ArrowDown" ? 1 : found.length - 1)) % found.length);
          } else if (e.key === "Enter" && found[at]) {
            pick(found[at]);
          }
        }}
      />
      {open && found.length > 0 && (
        <ul className="place-list" id={`${id}-list`} role="listbox" aria-label={`Stops matching ${text}`}>
          {found.map((s, i) => (
            // mousedown keeps the focus in the field, so the list survives until the click
            <li key={s.id} id={`${id}-${i}`} role="option" aria-selected={i === at} onMouseDown={(e) => e.preventDefault()} onMouseEnter={() => setAt(i)} onClick={() => pick(s)}>
              {s.name} <span className="muted">#{s.id}</span>
            </li>
          ))}
        </ul>
      )}
      <p className={open && !found.length && stops.length ? "tiny muted" : "visually-hidden"} role="status" style={{ margin: 0 }}>
        {open ? (found.length ? `${found.length} stops, use the arrow keys` : stops.length ? "No stop has that name." : "Loading stops") : ""}
      </p>
    </div>
  );
}
