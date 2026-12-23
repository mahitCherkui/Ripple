"use client";

import { Suspense, useCallback, useMemo } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import type { Stop } from "@/lib/api-types";
import { useLoad, useStoredList } from "@/lib/hooks";
import { StopBoard } from "@/components/StopBoard";
import { StopSearch } from "@/components/StopSearch";
import { Star } from "@/components/icons";

function MyStop() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const stopId = params.get("stop");
  const stops = useLoad(() => api.stops(), []);
  const favorites = useStoredList("ripple:favorites");

  const byId = useMemo(() => new Map((stops.data ?? []).map((s) => [s.stop_id, s])), [stops.data]);
  const choose = useCallback(
    (s: Stop) => router.push(`${pathname}?stop=${encodeURIComponent(s.stop_id)}`, { scroll: false }),
    [router, pathname],
  );

  const favStops = favorites.list.map((id) => byId.get(id)).filter((s): s is Stop => Boolean(s));
  const examples = (stops.data ?? []).slice(0, 4);

  return (
    <div className="page page-narrow">
      <div className="page-head">
        <h1>Will my bus be late?</h1>
        <p>
          When a crash slows Austin traffic, Ripple works out how late each bus will really be and gives you an honest
          range, with CapMetro&rsquo;s estimate beside it.
        </p>
      </div>

      {stops.data ? (
        <StopSearch stops={stops.data} onPick={choose} />
      ) : stops.error ? (
        <div className="error-box" role="alert">
          Couldn&rsquo;t load the list of stops. Check your connection and reload.
        </div>
      ) : (
        <div className="skeleton" style={{ height: 52 }} aria-busy="true" />
      )}

      {(favStops.length > 0 || (!stopId && examples.length > 0)) && (
        <div className="quick-row">
          {favStops.map((s) => (
            <button key={s.stop_id} type="button" className="btn" onClick={() => choose(s)} aria-pressed={s.stop_id === stopId}>
              <Star size={14} filled />
              {s.stop_name}
            </button>
          ))}
          {!stopId &&
            favStops.length === 0 &&
            examples.map((s) => (
              <button key={s.stop_id} type="button" className="btn" onClick={() => choose(s)}>
                {s.stop_name}
              </button>
            ))}
        </div>
      )}

      {stopId ? (
        <StopBoard
          key={stopId}
          stopId={stopId}
          stopName={byId.get(stopId)?.stop_name}
          favorite={favorites.has(stopId)}
          onToggleFavorite={() => favorites.toggle(stopId)}
        />
      ) : (
        <div className="empty-state">
          <h2>Pick a stop to start</h2>
          <p className="small">
            Search by cross street, tap the target to find stops near you, or try one above. Save a stop with the star and it
            stays here next time.
          </p>
        </div>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<div className="page page-narrow" />}>
      <MyStop />
    </Suspense>
  );
}
