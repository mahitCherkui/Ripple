"""Write the JSON the website reads, in the shape of the public API (/v1/...).

Until the Java API exists (Stage 4), the site reads these static files. The shapes are
the API contract, so swapping in the live API changes a base URL, not the UI.

    python -m evaluation.export --lake data/lake --raw data/raw --out data/export/v1

Everything is computed "as of" the newest bus data in the lake (generated_at), using
only information known by then, exactly as the live service will.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from evaluation.metrics import horizon_bucket
from models.arrival import ArrivalPredictor, SpeedLookup
from models.baselines import HistoricalAverage
from models.blend import blend_band
from models.duration import prepare
from pipeline import lake
from pipeline.geo import haversine_m
from pipeline.gtfs import Schedule
from pipeline.speeds import intervals

log = logging.getLogger("ripple.export")
TZ = "America/Chicago"
CRASH_AHEAD_M = 300.0
LATE_DATA_S = 120  # plan: if bus data is > 2 min old, show CapMetro's estimate and say so


# scoreboard.json uses short keys (the website's contract); the replay names them in words
CONDITION_KEYS = {"crash on the path ahead": "crash", "no crash on the path": "normal"}


def iso(ts) -> str | None:
    if ts is None or pd.isna(ts):
        return None
    return pd.Timestamp(ts).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def num(x, nd=1):
    return None if x is None or pd.isna(x) or not np.isfinite(x) else round(float(x), nd)


def write(path: Path, obj) -> None:
    """Write JSON atomically: readers see the old file or the new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), default=str))
    os.replace(tmp, path)


# --------------------------------------------------------------------------- pieces


def active_incidents(versions: pd.DataFrame, at: pd.Timestamp) -> pd.DataFrame:
    """Latest version of each report as known at `at`, keeping those still ACTIVE."""
    if versions.empty:
        return versions
    v = versions[versions["first_seen"] <= at].sort_values("first_seen")
    latest = v.groupby("incident_id").tail(1)
    seen_recently = latest["last_seen"] >= at - pd.Timedelta(minutes=15)
    return latest[(latest["status"] == "ACTIVE") & seen_recently]


def incidents_json(inc: pd.DataFrame, at: pd.Timestamp, model_path: Path) -> list[dict]:
    if inc.empty:
        return []
    expected = pd.DataFrame(index=inc.index, columns=["median", "low", "high"], dtype=float)
    if model_path.exists():
        with open(model_path, "rb") as fh:
            bundle = pickle.load(fh)
        frame = pd.DataFrame(
            {
                "published_date": inc["published"],
                "traffic_report_status_date_time": pd.NaT,
                "traffic_report_status": "ACTIVE",
                "issue_reported": inc["issue"],
                "latitude": inc["lat"],
                "longitude": inc["lon"],
                "agency": inc["agency"],
            },
            index=inc.index,
        )
        d = prepare(frame, now=at)
        if len(d):
            elapsed = d["duration_min"].to_numpy()
            try:
                pred = bundle["model"].predict(d, elapsed_min=elapsed)
            except ValueError as e:  # model trained on other features: show no clear time
                log.warning("crash-duration model unusable (%s); expected_clear left null", str(e)[:80])
                pred = None
            # remaining = total - elapsed
            for c in ("median", "low", "high") if pred is not None else ():
                expected.loc[d.index, c] = np.maximum(pred[c].to_numpy() - elapsed, 0)
    out = []
    for i, r in inc.iterrows():
        cat = prepare_category(r["issue"])
        out.append(
            {
                "incident_id": r["incident_id"],
                "issue": r["issue"],
                "category": cat,
                "lat": num(r["lat"], 6),
                "lon": num(r["lon"], 6),
                "address": r["address"],
                "published": iso(r["published"]),
                "status": r["status"],
                "expected_clear": {
                    "median_min": num(expected.loc[i, "median"], 0),
                    "low_min": num(expected.loc[i, "low"], 0),
                    "high_min": num(expected.loc[i, "high"], 0),
                },
                "rider_delay_min": None,  # Stage 5: needs the crash-impact model
            }
        )
    out.sort(key=lambda x: x["published"] or "", reverse=True)
    return out


def prepare_category(issue: str) -> str:
    from models.duration import CATEGORY

    return CATEGORY.get(issue, "other")


def speeds_geojson(segments, speeds, at, usual: HistoricalAverage, route_of_shape) -> dict:
    lookup = SpeedLookup.as_of(speeds, at, fresh_min=15)
    seen = set(speeds["segment_id"])
    seg = segments[segments["segment_id"].isin(seen)]
    last_block = speeds[speeds["block"] <= at].groupby("segment_id")["block"].max()
    nb = speeds[speeds["block"] >= at - pd.Timedelta("15min")].groupby("segment_id")["n_buses"].sum()
    usual_f = usual.predict_frame(seg["segment_id"], [at] * len(seg)).set_index("segment_id")["pred"]
    feats = []
    for r in seg.itertuples(index=False):
        mph = lookup.recent.get(r.segment_id)
        age = (at - last_block[r.segment_id]).total_seconds() / 60 if r.segment_id in last_block else None
        feats.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": [list(c) for c in r.coords]},
                "properties": {
                    "segment_id": r.segment_id,
                    "route_id": route_of_shape.get(r.shape_id),
                    "speed_mph": num(mph),
                    "usual_mph": num(usual_f.get(r.segment_id)),
                    "n_buses": int(nb.get(r.segment_id, 0)),
                    "minutes_since_last_bus": num(age, 0),
                    "observed": mph is not None,
                },
            }
        )
    return {"type": "FeatureCollection", "features": feats}


def forecasts(segments, speeds, at, usual: HistoricalAverage, out_dir: Path) -> int:
    """Baseline forecasts until the graph model exists: recent speed decaying toward usual.

    The range is the spread of observed 5-minute speeds on that segment in the sample,
    which is crude; the GNN's quantile outputs + conformal calibration replace it.
    """
    lookup = SpeedLookup.as_of(speeds, at, fresh_min=15)
    spread = speeds.groupby("segment_id")["speed_mph"].agg(lambda s: s.quantile(0.9) - s.quantile(0.1))
    n = 0
    for seg_id in speeds["segment_id"].unique():
        horizons = []
        for minutes, w in ((15, 0.7), (30, 0.4), (60, 0.1)):
            target = at + pd.Timedelta(minutes=minutes)
            u = float(usual.predict(pd.Index([seg_id]), target).iloc[0])
            r = lookup.recent.get(seg_id)
            mid = u if r is None else w * r + (1 - w) * u
            half = max(float(spread.get(seg_id, 0) or 0) / 2, 2.0)
            horizons.append(
                {"minutes": minutes, "low": num(max(mid - half, 0)), "mid": num(mid), "high": num(mid + half)}
            )
        write(out_dir / "forecast" / f"{seg_id.replace(':', '_')}.json",
              {"segment_id": seg_id, "issued_at": iso(at), "horizons": horizons, "model": "baseline"})
        n += 1
    return n


def arrivals(schedule, segments, matched, speeds, official, inc, at, model_path: Path | None, out_dir: Path,
             predictor: ArrivalPredictor | None = None, bundle: dict | None = None,
             rows_out: list | None = None) -> int:
    """Live arrivals for every stop, as of `at`.

    Physics model first (segment travel times), then the trained model (models/arrival_ml)
    corrects it using CapMetro's estimate and the bus's state, then the conformal widening
    learned in scoring turns its 10-90 band into an honest 80% range. Without a trained
    model or a CapMetro estimate, the physics prediction is shown with no range.
    """
    from evaluation.score_arrivals import schedule_delay
    from models.arrival import trip_pace
    from models.arrival_ml import crash_on_path

    # the live loop passes a predictor (dwell fit on the whole lake) and a loaded model
    if predictor is None:
        predictor = ArrivalPredictor(schedule, segments).fit_dwell(intervals(matched, schedule))
    on = matched[(~matched["off_route"]) & (matched["fetched_at"] <= at)]
    window = on[on["fetched_at"] > at - pd.Timedelta(minutes=12)]
    hist = {k: g.sort_values("ts") for k, g in window.groupby(["vehicle_id", "trip_id"])}
    latest = on[on["fetched_at"] > at - pd.Timedelta(seconds=90)].sort_values("fetched_at")
    latest = latest.groupby(["vehicle_id", "trip_id"]).tail(1)
    lookup = SpeedLookup.as_of(speeds, at)
    trips = schedule.trips.set_index("trip_id")
    stops = schedule.stops.set_index("stop_id")
    cap = official[official["made_at"] <= at].sort_values("made_at")
    cap = cap.groupby(["trip_id", "stop_id"]).tail(1).set_index(["trip_id", "stop_id"])
    cap_made = cap["made_at"]
    cap = cap["predicted"]
    local_midnight = at.tz_convert(TZ).normalize()

    parts, crash_of = [], {}
    for p in latest.itertuples(index=False):
        pred = predictor.predict_trip(p.trip_id, p.dist_m, p.ts, lookup, max_horizon_s=60 * 60)
        if pred.empty:
            continue
        pred["issued_at"] = at
        pred["fix_ts"] = p.ts
        pred["vehicle_id"] = p.vehicle_id
        pred["route_id"] = trips.loc[p.trip_id, "route_id"]
        pred["pace_ratio"] = trip_pace(schedule, hist.get((p.vehicle_id, p.trip_id), pd.DataFrame()))
        pred["delay_now_s"] = schedule_delay(schedule, p.trip_id, p.dist_m, p.ts)
        # key by stop_sequence: loop routes serve the same stop twice in one trip
        st = schedule.trip_stops(p.trip_id).set_index("stop_sequence")
        up = st.loc[pred["stop_sequence"]]
        pred["crash_on_path"] = crash_on_path(up["stop_lat"].to_numpy(), up["stop_lon"].to_numpy(),
                                              inc[["lat", "lon"]] if not inc.empty else pd.DataFrame())
        parts.append(pred)
        if not inc.empty:
            for r in pred.itertuples(index=False):
                s = st.loc[r.stop_sequence]
                dist = haversine_m(s["stop_lat"], s["stop_lon"], inc["lat"], inc["lon"])
                if (dist < CRASH_AHEAD_M).any():
                    # only stops at or after the crash: the bus meets it on the way there
                    crash_of[p.trip_id] = (r.stop_sequence,
                                           {"incident_id": inc.iloc[int(np.argmin(dist))]["incident_id"],
                                            "extra_min": None})
                    break
    if not parts:
        return 0
    P = pd.concat(parts, ignore_index=True)
    P["capmetro"] = [cap.get((t, s)) for t, s in zip(P["trip_id"], P["stop_id"], strict=True)]
    P["capmetro"] = pd.to_datetime(P["capmetro"], utc=True)
    P["capmetro_made_at"] = pd.to_datetime(
        [cap_made.get((t, s)) for t, s in zip(P["trip_id"], P["stop_id"], strict=True)], utc=True)
    utc = "datetime64[ns, UTC]"
    P["shown"] = P["predicted"].astype(utc)
    P["low"] = pd.Series(pd.NaT, index=P.index, dtype=utc)
    P["high"] = pd.Series(pd.NaT, index=P.index, dtype=utc)
    P["model"] = "physics"
    if bundle is None and model_path is not None and model_path.exists():
        with open(model_path, "rb") as fh:
            bundle = pickle.load(fh)
    if bundle is not None:
        ok = P["capmetro"].notna()
        if ok.any():
            ml = bundle["model"].predict(P[ok])
            qn = bundle.get("q_norm", {})  # calibrated multiples of band width (normalized conformal)
            hb = horizon_bucket((P.loc[ok, "predicted"] - at).dt.total_seconds() / 60)
            q = hb.map(lambda b: qn.get(int(b)) if pd.notna(b) else None).astype(float)
            q = q.where(np.isfinite(q)).clip(lower=0.0)  # never narrower than the model's own band
            width = (ml["ml_high"] - ml["ml_low"]).dt.total_seconds().clip(lower=30.0)
            pad = pd.to_timedelta(q * width, unit="s")  # NaN -> NaT: no range without calibration
            # blend with CapMetro by predicted horizon (weights refit hourly, models/blend.py);
            # the band moves with the blended middle, then gets the calibrated widening
            ml = blend_band(ml, P.loc[ok, "capmetro"].astype(utc), hb, bundle.get("blend_w", {}))
            P.loc[ok, "shown"] = ml["ml_predicted"].astype(utc)
            P.loc[ok, "low"] = (ml["ml_low"] - pad).astype(utc)
            P.loc[ok, "high"] = (ml["ml_high"] + pad).astype(utc)
            P.loc[ok, "model"] = "trained"

    if rows_out is not None:  # the live loop logs what it served
        rows_out.append(P[["trip_id", "stop_id", "stop_sequence", "route_id", "vehicle_id", "shown", "low", "high",
                           "capmetro", "model", "crash_on_path"]].assign(issued_at=at))
    by_stop: dict[str, list] = {}
    for r in P.itertuples(index=False):
        # GTFS times past 24:00 are on the previous service day: anchor each time to the
        # midnight that puts it nearest to now
        now_s = (at.tz_convert(TZ) - local_midnight).total_seconds()
        day_shift = round((r.scheduled_s - now_s) / 86400)
        sched = local_midnight + pd.Timedelta(seconds=int(r.scheduled_s) - 86400 * day_shift)
        by_stop.setdefault(r.stop_id, []).append(
            {
                "trip_id": r.trip_id,
                "route_id": r.route_id,
                "stop_id": r.stop_id,
                "headsign": trips.loc[r.trip_id, "trip_headsign"],
                "scheduled": iso(sched),
                "ripple": {"predicted": iso(r.shown), "low": iso(r.low), "high": iso(r.high)},
                "capmetro_predicted": iso(r.capmetro),
                "crash_ahead": (crash_of[r.trip_id][1]
                                if r.trip_id in crash_of and r.stop_sequence >= crash_of[r.trip_id][0] else None),
                "suggestion": None,
                "model": r.model,
            }
        )
    data_age = (at - on["ts"].max()).total_seconds() if len(on) else None
    for stop_id, rows in by_stop.items():
        rows.sort(key=lambda x: x["ripple"]["predicted"])
        write(
            out_dir / "arrivals" / f"{stop_id}.json",
            {
                "stop_id": stop_id,
                "stop_name": stops.loc[stop_id, "stop_name"] if stop_id in stops.index else stop_id,
                "generated_at": iso(at),
                "data_age_s": num(data_age, 0),
                "data_late": bool(data_age is not None and data_age > LATE_DATA_S),
                "arrivals": rows,
            },
        )
    return len(by_stop)


def scoreboard(results_path: Path, at: pd.Timestamp) -> dict:
    res = json.loads(results_path.read_text()) if results_path.exists() else {}
    h2h = res.get("head_to_head", {})
    by_h = []
    for row in h2h.get("by_horizon", []):
        by_h.append(
            {
                "horizon_min": row["horizon_min"],
                "n": row["n"],
                "capmetro_mae_s": row["capmetro"]["mae_s"],
                "ripple_mae_s": row["ripple"]["mae_s"],
                "physics_mae_s": row.get("physics", {}).get("mae_s"),
                "capmetro_bias_s": row["capmetro"]["bias_s"],
                "coverage_80": row.get("coverage_80"),
            }
        )
    if not by_h:  # Stage 1 only: CapMetro's own error
        for k, v in res.get("capmetro_error", {}).items():
            by_h.append({"horizon_min": int(k.split("_")[0]), "n": v["n"], "capmetro_mae_s": v["mae_s"],
                         "ripple_mae_s": None, "capmetro_bias_s": v["bias_s"]})
    overall = h2h.get("overall", {})
    day = at.tz_convert(TZ).strftime("%Y-%m-%d")
    days = []
    if overall:
        days.append({"date": day, "n": overall["ripple"]["n"],
                     "capmetro_mae_s": overall["capmetro"]["mae_s"],
                     "ripple_mae_s": overall["ripple"]["mae_s"],
                     "coverage_80": h2h.get("coverage_80")})
    return {
        "generated_at": iso(at),
        "data_span_utc": [iso(t) for t in res.get("data_span_utc") or []],
        "test_period_from": iso(res.get("split", {}).get("cut")),
        "by_horizon": by_h,
        "by_condition": [
            {"condition": CONDITION_KEYS.get(c["condition"], c["condition"]), "n": c["n"],
             "ripple_mae_s": c["ripple"]["mae_s"],
             "capmetro_mae_s": c["capmetro"]["mae_s"], "coverage_80": c.get("coverage_80")}
            for c in h2h.get("by_condition", [])
        ],
        "days": days,
        "coverage_80": h2h.get("coverage_80"),
        "note": res.get("note", ""),
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--out", type=Path, default=Path("data/export/v1"))
    ap.add_argument("--results", type=Path, default=Path("docs/results/arrivals.json"))
    ap.add_argument("--arrival-model", type=Path, default=Path("data/models/arrival_gbm.pkl"))
    ap.add_argument("--duration-model", type=Path, default=Path("data/models/crash_duration.pkl"))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    schedule = Schedule.load(args.raw, args.lake / "gtfs")
    segments = pd.read_parquet(args.lake / "segments.parquet")
    matched = lake.read("matched_pings", args.lake)
    speeds = lake.read("segment_speeds", args.lake)
    official = lake.read("official_predictions", args.lake)
    versions = lake.read("incident_versions", args.lake)
    at = matched["fetched_at"].max()

    route_of_shape = schedule.trips.drop_duplicates("shape_id").set_index("shape_id")["route_id"].to_dict()
    usual = HistoricalAverage(min_obs=1).fit(speeds)
    inc = active_incidents(versions, at)

    stops = schedule.stops
    write(args.out / "stops.json", [
        {"stop_id": s.stop_id, "stop_name": s.stop_name, "lat": round(s.stop_lat, 6), "lon": round(s.stop_lon, 6)}
        for s in stops.itertuples(index=False)
    ])
    write(args.out / "incidents.json",
          {"generated_at": iso(at), "incidents": incidents_json(inc, at, args.duration_model)})
    write(args.out / "speeds.geojson", speeds_geojson(segments, speeds, at, usual, route_of_shape))
    n_fc = forecasts(segments, speeds, at, usual, args.out)
    n_arr = arrivals(schedule, segments, matched, speeds, official, inc, at, args.arrival_model, args.out)
    write(args.out / "scoreboard.json", scoreboard(args.results, at))
    log.info("exported as of %s: %d stops with arrivals, %d forecasts, %d active incidents",
             iso(at), n_arr, n_fc, len(inc))


if __name__ == "__main__":
    main()
