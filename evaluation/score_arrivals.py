"""Score arrival predictions: CapMetro alone (Stage 1), then Ripple vs CapMetro head-to-head.

Stage 1 check: "you can say how far off the official predictions are, using your own data."
For every bus we saw reach a stop, take the CapMetro prediction that was in force 5, 10
and 20 minutes before, and compare it with when the bus really arrived.

Head-to-head: replay the recording minute by minute. At each issue time Ripple predicts
every remaining stop of every active trip using only what was known then, and we pair each
prediction with the CapMetro prediction in force at the same moment for the same stop, so
both are scored on exactly the same (time, trip, stop) set.

Ranges: one AdaptiveConformal per horizon bucket, updated only when an outcome has
actually happened before the current issue time, as it would be live.

    python -m evaluation.score_arrivals --lake data/lake --raw data/raw
"""

from __future__ import annotations

import argparse
import heapq
import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from evaluation.leakage import assert_no_future
from evaluation.metrics import coverage, epoch_s, horizon_bucket, summarize
from evaluation.outcomes import match_actual
from models.arrival import ArrivalPredictor, SpeedLookup, trip_pace
from models.arrival_ml import FEATURES, ArrivalGBM, active_incidents, crash_on_path, time_split
from models.arrival_ml import tune as tune_gbm
from models.blend import blend_band, errors_s, fit_weights, rolling_blend
from models.conformal import AdaptiveConformal, conformity_scores, serving_q_norm
from models.registry import Registry
from pipeline import lake
from pipeline.gtfs import Schedule
from pipeline.speeds import intervals

BAND = ["ml_predicted", "ml_low", "ml_high"]
CAL_WINDOW = pd.Timedelta("6h")  # outcomes used to calibrate served ranges
MIN_CAL_ROWS = 2000
log = logging.getLogger("ripple.score")
HORIZONS_MIN = (5, 10, 20)


# ------------------------------------------------------------------------ CapMetro alone


def in_force(official: pd.DataFrame, queries: pd.DataFrame, at_col: str, with_made_at: bool = False):
    """CapMetro's prediction for (trip, stop) that was current at queries[at_col].

    with_made_at: also return when that prediction last changed (its age is a feature).
    """
    q = queries[["trip_id", "stop_id", at_col]].reset_index()
    q[at_col] = q[at_col].astype("datetime64[us, UTC]")  # merge_asof needs one time unit
    q = q.sort_values(at_col)
    o = official.sort_values("made_at")[["trip_id", "stop_id", "made_at", "predicted"]].rename(
        columns={"predicted": "_official"}
    )
    o["made_at"] = o["made_at"].astype("datetime64[us, UTC]")
    m = pd.merge_asof(
        q, o, left_on=at_col, right_on="made_at", by=["trip_id", "stop_id"],
        direction="backward", tolerance=pd.Timedelta(minutes=10),
    )
    m = m.set_index("index")
    if with_made_at:
        return m["_official"].reindex(queries.index), m["made_at"].reindex(queries.index)
    return m["_official"].reindex(queries.index)


def capmetro_error(official: pd.DataFrame, actual: pd.DataFrame) -> dict:
    out = {}
    for h in HORIZONS_MIN:
        q = actual[["trip_id", "stop_id", "actual"]].copy()
        q["at"] = q["actual"] - pd.Timedelta(minutes=h)
        pred = in_force(official, q, "at")
        err = (pred - q["actual"]).dt.total_seconds()
        out[f"{h}_min_before"] = summarize(err)
    return out


# --------------------------------------------------------------------------- head-to-head


def schedule_delay(schedule: Schedule, trip_id: str, dist_m: float, ts: pd.Timestamp) -> float:
    """How late the bus is right now: fix time minus the timetable time at its position."""
    st = schedule.trip_stops(trip_id)
    sched = float(np.interp(dist_m, st["dist_m"].to_numpy(), st["arrival_s"].to_numpy().astype(float)))
    local = ts.tz_convert("America/Chicago")
    now_s = local.hour * 3600 + local.minute * 60 + local.second
    # trip times past 24:00 in GTFS belong to the previous service day: nearest-day wrap
    return float((now_s - sched + 43200) % 86400 - 43200)


def replay(
    schedule: Schedule,
    segments: pd.DataFrame,
    matched: pd.DataFrame,
    speeds: pd.DataFrame,
    actual: pd.DataFrame,
    official: pd.DataFrame,
    warmup_min: float = 20,
    step_s: int = 60,
    use_pace: bool = False,  # off: hurt badly in the first ablation (docs/results)
    use_recent: bool = True,
    use_dwell: bool = True,
    incidents: pd.DataFrame | None = None,
) -> pd.DataFrame:
    iv = intervals(matched, schedule)
    predictor = ArrivalPredictor(schedule, segments).fit_dwell(iv)
    if not use_dwell:
        predictor.dwell_s = 0.0
    on = matched[~matched["off_route"]].sort_values("fetched_at")
    start = on["fetched_at"].min() + pd.Timedelta(minutes=warmup_min)
    end = actual["actual"].max()
    issue_times = pd.date_range(start.ceil("min"), end, freq=f"{step_s}s")

    rows = []
    for t in issue_times:
        window = on[(on["fetched_at"] <= t) & (on["fetched_at"] > t - pd.Timedelta(minutes=12))]
        fresh = window[window["fetched_at"] > t - pd.Timedelta(seconds=90)]
        latest = fresh.groupby(["vehicle_id", "trip_id"]).tail(1)
        hist = {k: g for k, g in window.groupby(["vehicle_id", "trip_id"])}
        lookup = SpeedLookup.as_of(speeds, t) if use_recent else SpeedLookup({})
        active = active_incidents(incidents, t)
        for p in latest.itertuples(index=False):
            h = hist[(p.vehicle_id, p.trip_id)].sort_values("ts")
            pace_ratio = trip_pace(schedule, h)
            # the clock starts when the bus was AT dist_m (its fix time), not at the issue time
            pred = predictor.predict_trip(p.trip_id, p.dist_m, p.ts, lookup, pace=pace_ratio if use_pace else 1.0)
            if pred.empty:
                continue
            pred["issued_at"] = t
            pred["position_known_at"] = p.fetched_at
            pred["fix_ts"] = p.ts
            pred["vehicle_id"] = p.vehicle_id
            pred["pace_ratio"] = pace_ratio
            pred["delay_now_s"] = schedule_delay(schedule, p.trip_id, p.dist_m, p.ts)
            if not active.empty:
                st = schedule.trip_stops(p.trip_id).set_index("stop_sequence").loc[pred["stop_sequence"]]
                pred["crash_on_path"] = crash_on_path(st["stop_lat"].to_numpy(), st["stop_lon"].to_numpy(), active)
            else:
                pred["crash_on_path"] = 0.0
            rows.append(pred)
    if not rows:
        return pd.DataFrame()
    r = pd.concat(rows, ignore_index=True)
    assert_no_future(r, "position_known_at", "issued_at")

    r["actual"] = match_actual(r, actual)
    r = r.dropna(subset=["actual"])
    r = r[r["actual"] > r["issued_at"]]
    r["capmetro"], r["capmetro_made_at"] = in_force(official, r, "issued_at", with_made_at=True)
    r = r.dropna(subset=["capmetro"])  # head-to-head only where both made a prediction
    r["horizon_min"] = (r["actual"] - r["issued_at"]).dt.total_seconds() / 60
    r["bucket"] = horizon_bucket(r["horizon_min"])  # true horizon: for reporting only
    # what was knowable at issue time: the *predicted* horizon picks the range calibrator
    r["pred_bucket"] = horizon_bucket((r["predicted"] - r["issued_at"]).dt.total_seconds() / 60)
    r["ripple_err_s"] = (r["predicted"] - r["actual"]).dt.total_seconds()
    r["capmetro_err_s"] = (r["capmetro"] - r["actual"]).dt.total_seconds()
    return r.reset_index(drop=True)


ALPHA_FLOOR = 0.05  # see add_ranges
MIN_WARM = 200


def add_ranges(r: pd.DataFrame, lo_col: str, hi_col: str, cal: pd.DataFrame | None = None,
               alpha: float = 0.2, gamma: float = 0.01) -> pd.DataFrame:
    """Online 80% ranges on top of the model's [lo, hi] band: normalized adaptive conformal.

    * Score = how far outside the band the truth fell, divided by the band's width, so a
      score learned at one horizon means the same at another (locally adaptive CQR).
    * One calibrator per *predicted* horizon (knowable at issue time), warm-started from
      `cal`: held-out rows whose outcomes were known before the test period. A bucket with
      fewer than MIN_WARM calibration rows borrows the pooled scores of all buckets.
    * Outcomes feed back only once the bus has actually arrived (a heap ordered by arrival
      time), and each range is judged with the q that was in force when it was issued.
    * alpha_t is floored at ALPHA_FLOOR: with feedback delayed by up to 45 min, a burst of
      misses otherwise drives plain ACI to "infinite range" for long stretches. The floor
      bounds the range at the 95th percentile of recent scores instead.
    """
    def ts(x):
        return x.map(pd.Timestamp.timestamp).to_numpy()

    def norm_scores(y, lo, hi):
        return conformity_scores(y, lo, hi) / np.maximum(hi - lo, 30.0)

    r = r.sort_values("issued_at").reset_index(drop=True)
    buckets = r["pred_bucket"].to_numpy()
    aci = {b: AdaptiveConformal(alpha=alpha, gamma=gamma) for b in pd.unique(buckets[~pd.isna(buckets)])}
    if cal is not None and len(cal):
        cal = cal.dropna(subset=["pred_bucket"])
        all_s = norm_scores(ts(cal["actual"]), ts(cal[lo_col]), ts(cal[hi_col]))
        for bk, a in aci.items():
            m = (cal["pred_bucket"] == bk).to_numpy()
            a.scores.extend((all_s[m] if m.sum() >= MIN_WARM else all_s)[-a.window:].tolist())

    pending: list = []  # heap of (actual_time, row index, q issued)
    q_issued = np.full(len(r), np.nan)
    lo_s, hi_s, y_s = ts(r[lo_col]), ts(r[hi_col]), ts(r["actual"])
    width = np.maximum(hi_s - lo_s, 30.0)
    issued, actual = r["issued_at"].to_numpy(), r["actual"].to_numpy()
    for i in range(len(r)):
        while pending and pending[0][0] <= issued[i]:
            _, j, q = heapq.heappop(pending)
            a = aci[buckets[j]]
            covered = bool(lo_s[j] - q * width[j] <= y_s[j] <= hi_s[j] + q * width[j])
            a.alpha_t = max(a.alpha_t + a.gamma * (a.alpha - (0.0 if covered else 1.0)), ALPHA_FLOOR)
            a.scores.append(float(norm_scores(y_s[j], lo_s[j], hi_s[j])))
        if pd.isna(buckets[i]):
            continue
        q = aci[buckets[i]].q
        q_issued[i] = q
        heapq.heappush(pending, (actual[i], i, q))
    pad = np.where(np.isfinite(q_issued), q_issued * width, np.nan)  # no range until calibrated
    r["range_s"] = pad
    r["q_norm"] = q_issued
    r["low"] = r[lo_col] - pd.to_timedelta(pad, unit="s")
    r["high"] = r[hi_col] + pd.to_timedelta(pad, unit="s")
    return r


def head_to_head(r: pd.DataFrame, sources: dict[str, str]) -> dict:
    """sources: name -> error column. Every source is scored on exactly the same rows."""
    by_h = []
    for b, g in r.groupby("bucket"):
        finite = np.isfinite(g["range_s"])
        row = {"horizon_min": int(b), "n": int(len(g))}
        row.update({name: summarize(g[col]) for name, col in sources.items()})
        row["coverage_80"] = coverage(
            epoch_s(g.loc[finite, "actual"]),
            epoch_s(g.loc[finite, "low"]),
            epoch_s(g.loc[finite, "high"]),
        )
        row["mean_range_width_s"] = (
            round(float((g.loc[finite, "high"] - g.loc[finite, "low"]).dt.total_seconds().mean()), 1)
            if finite.any() else None
        )
        row["ranges_issued"] = int(finite.sum())
        by_h.append(row)
    by_cond = []
    if "crash_on_path" in r:
        for name, m in (("crash on the path ahead", r["crash_on_path"] > 0),
                        ("no crash on the path", r["crash_on_path"] <= 0)):
            if m.any():
                fm = m & np.isfinite(r["range_s"])
                by_cond.append({"condition": name, "n": int(m.sum()),
                                **{name_: summarize(r.loc[m, col]) for name_, col in sources.items()},
                                "coverage_80": coverage(epoch_s(r.loc[fm, "actual"]),
                                                        epoch_s(r.loc[fm, "low"]),
                                                        epoch_s(r.loc[fm, "high"])) if fm.any() else None})
    fin = np.isfinite(r["range_s"])
    latest = {}  # calibrator state at the end: multiples of band width, by predicted horizon
    for b, g in r[fin].groupby("pred_bucket"):
        latest[int(b)] = round(float(g["q_norm"].iloc[-1]), 4)
    return {
        "overall": {name: summarize(r[col]) for name, col in sources.items()},
        "coverage_80": coverage(epoch_s(r.loc[fin, "actual"]), epoch_s(r.loc[fin, "low"]),
                                epoch_s(r.loc[fin, "high"])),
        "by_horizon": by_h,
        "by_condition": by_cond,
        "latest_q_norm_by_predicted_horizon": latest,
        "speed_sources": r["main_source"].value_counts(normalize=True).round(3).to_dict(),
    }


def scope_note(results: dict) -> str:
    """Say plainly how far the result reaches: a sample, or one continuous recording."""
    n = ((results.get("head_to_head") or {}).get("overall") or {}).get("ripple", {}).get("n", 0)
    span = results.get("data_span_utc") or []
    hours = (pd.Timestamp(span[1]) - pd.Timestamp(span[0])).total_seconds() / 3600 if len(span) == 2 else 0
    if n < 50_000 or hours < 12:
        return ("Sample-sized result from one recording window; it is not evidence for or against "
                "Ripple. The real comparison needs weeks of data split by date.")
    days = max(1, round(hours / 24))
    return (f"Held-out result: {n:,} predictions over {hours:.0f} hours of one continuous recording "
            f"({days} day{'s' if days > 1 else ''}), never used for training. It covers these days only; "
            "weekday, weekend and weather patterns need weeks of data.")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--out", type=Path, default=Path("docs/results/arrivals.json"))
    ap.add_argument("--model", type=Path, default=Path("data/models/arrival_gbm.pkl"))
    ap.add_argument("--tune", action="store_true", help="walk-forward hyperparameter search before fitting")
    ap.add_argument("--warmup-min", type=float, default=20, help="history before the first issue time")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    official = lake.read("official_predictions", args.lake)
    actual = lake.read("actual_arrivals", args.lake)
    matched = lake.read("matched_pings", args.lake)
    speeds = lake.read("segment_speeds", args.lake)
    segments = pd.read_parquet(args.lake / "segments.parquet")
    schedule = Schedule.load(args.raw, args.lake / "gtfs")

    span = [str(matched["ts"].min()), str(matched["ts"].max())]
    results = {
        "data_span_utc": span,
        "buses": int(matched["vehicle_id"].nunique()),
        "trips": int(matched["trip_id"].nunique()),
        "stop_arrivals_observed": int(len(actual)),
        "capmetro_error": capmetro_error(official, actual),
    }
    incidents = lake.read("incident_versions", args.lake)
    r = replay(schedule, segments, matched, speeds, actual, official, warmup_min=args.warmup_min,
               incidents=incidents)
    if not r.empty:
        trips = schedule.trips.set_index("trip_id")["route_id"]
        r["route_id"] = r["trip_id"].map(trips)
        results["physics_full_span"] = {
            "physics": summarize(r["ripple_err_s"]), "capmetro": summarize(r["capmetro_err_s"]),
        }
        # every replayed prediction with its features and outcome, for offline tuning
        # (models/tune_arrival.py) without re-running the 15-minute replay
        r.drop(columns=["capmetro_made_at"], errors="ignore").to_parquet(Path(args.lake) / "arrival_replay.parquet")
        train, test, cut = time_split(r)
        results["split"] = {"cut": str(cut), "train_rows": int(len(train)), "test_rows": int(len(test))}
        if len(train) >= 500 and len(test) >= 200:
            # the last quarter of the training period calibrates the ranges; the model that
            # is scored never saw those rows
            cal_from = train["issued_at"].quantile(0.75)
            fit_rows = train[train["actual"] < cal_from]
            cal = train[train["issued_at"] >= cal_from]
            params, tuning = {}, None
            if args.tune:
                params, tuning = tune_gbm(fit_rows)  # walk-forward inside the fit period only
                results["tuning"] = {"best": params, "grid": tuning}
                log.info("tuned arrival model: %s", params)
            gbm = ArrivalGBM(**params).fit(fit_rows)
            cal = pd.concat([cal, gbm.predict(cal)], axis=1)
            cal["pred_bucket"] = horizon_bucket((cal["predicted"] - cal["issued_at"]).dt.total_seconds() / 60)
            # blend with CapMetro per horizon (models/blend.py); the calibration slice uses its own
            # weights (it only warm-starts the range calibrator), the test period refits hourly
            # from past outcomes only, exactly as serving does
            ok = cal["capmetro"].notna()
            cal_w = fit_weights(errors_s(cal.loc[ok, "ml_predicted"], cal.loc[ok, "actual"]),
                                errors_s(cal.loc[ok, "capmetro"], cal.loc[ok, "actual"]), cal.loc[ok, "pred_bucket"])
            cal[BAND] = blend_band(cal[BAND], cal["capmetro"], cal["pred_bucket"], cal_w)
            test = pd.concat([test, gbm.predict(test)], axis=1)
            test["ml_model_predicted"] = test["ml_predicted"]
            test["ml_model_err_s"] = (test["ml_model_predicted"] - test["actual"]).dt.total_seconds()
            shift = rolling_blend(test) - test["ml_predicted"]
            for c in BAND:
                test[c] = test[c] + shift
            test["ml_err_s"] = (test["ml_predicted"] - test["actual"]).dt.total_seconds()
            test = add_ranges(test, "ml_low", "ml_high", cal=cal)
            results["split"].update({"fit_rows": int(len(fit_rows)), "calibration_rows": int(len(cal)),
                                     "calibration_from": str(cal_from)})
            results["head_to_head"] = head_to_head(
                test, {"ripple": "ml_err_s", "model_only": "ml_model_err_s", "physics": "ripple_err_s",
                       "capmetro": "capmetro_err_s"}
            )
            results["feature_importance_s"] = gbm.importance(test)
            keep = ["issued_at", "trip_id", "stop_sequence", "actual", "predicted", "capmetro", "ml_predicted",
                    "ml_model_predicted",
                    "ml_low", "ml_high", "bucket", "pred_bucket", "route_id"]
            test[keep].to_parquet(Path(args.lake) / "arrival_test_rows.parquet")  # for offline calibration work
            final = ArrivalGBM(**params).fit(r[r["actual"] <= r["issued_at"].max()])  # live: all outcomes
            # served ranges: a quantile over the last CAL_WINDOW of held-out outcomes, floored at
            # the model's own band (the ACI end state above swings with the last hour's traffic)
            recent = test[test["issued_at"] > test["issued_at"].max() - CAL_WINDOW]
            q_serve = serving_q_norm(recent["actual"], recent["ml_low"], recent["ml_high"], recent["pred_bucket"])
            ok = recent["capmetro"].notna()
            w_serve = fit_weights(errors_s(recent.loc[ok, "ml_model_predicted"], recent.loc[ok, "actual"]),
                                  errors_s(recent.loc[ok, "capmetro"], recent.loc[ok, "actual"]),
                                  recent.loc[ok, "pred_bucket"])
            bundle = {"model": final, "q_norm": q_serve, "blend_w": w_serve}
            reg = Registry(args.model.parent / "registry", args.model)
            version = reg.register(bundle, {
                "kind": "arrival_gbm",
                "features": list(FEATURES),
                "hyperparameters": {k: getattr(final, k) for k in
                                    ("learning_rate", "max_leaf_nodes", "min_samples_leaf",
                                     "l2_regularization", "max_iter")},
                "trained_through": str(r["issued_at"].max()),
                "train_rows": int((r["actual"] <= r["issued_at"].max()).sum()),
                "data_span_utc": results["data_span_utc"],
                "held_out": {"from": str(cut), "rows": int(len(test)),
                             "mae_s": results["head_to_head"]["overall"]["ripple"]["mae_s"],
                             "capmetro_mae_s": results["head_to_head"]["overall"]["capmetro"]["mae_s"],
                             "coverage_80": results["head_to_head"]["coverage_80"]},
            })
            # shadow hour: last run's model (waiting) vs the champion, on rows issued after the
            # waiting model's training ended, so neither has seen them; this run's model waits
            decision = reg.decide(r, lambda bnd, rows: bnd["model"].predict(rows)["ml_predicted"], exclude=version)
            results["model_registry"] = {"registered": version, "champion": reg.champion(),
                                         "decision": None if decision is None else decision.__dict__}
            if decision is not None:
                log.info("registry: %s -> %s (%s)", decision.challenger,
                         "PROMOTED" if decision.promoted else "kept champion", decision.reason)
            # recalibrate whichever model is live, on recent outcomes it has not trained on
            champ = reg.champion()
            if champ is not None:
                through = pd.Timestamp(reg.card(champ)["trained_through"])
                unseen = r[(r["issued_at"] > through) & r["actual"].notna()]
                unseen = unseen[unseen["issued_at"] > unseen["issued_at"].max() - CAL_WINDOW] if len(unseen) else unseen
                if len(unseen) >= MIN_CAL_ROWS:
                    unseen = unseen[unseen["capmetro"].notna()]
                    band = reg.load(champ)["model"].predict(unseen)
                    w_live = fit_weights(errors_s(band["ml_predicted"], unseen["actual"]),
                                         errors_s(unseen["capmetro"], unseen["actual"]), unseen["pred_bucket"])
                    band = blend_band(band, unseen["capmetro"], unseen["pred_bucket"], w_live)
                    q_live = serving_q_norm(unseen["actual"], band["ml_low"], band["ml_high"], unseen["pred_bucket"])
                    note = f"{len(unseen)} unseen rows"
                else:  # champion trained on everything so far: use the same recipe's held-out values
                    q_live, w_live, note = q_serve, w_serve, "held-out rows of this run's recipe"
                reg.recalibrate(q_live, note, blend_w=w_live)
                results["model_registry"]["live_blend_w"] = w_live
                results["model_registry"]["live_q_norm"] = q_live
                results["model_registry"]["live_q_from"] = note
            scored = test.rename(columns={"ml_predicted": "ripple"})
        else:
            log.warning("too few rows for a time split (%d train, %d test)", len(train), len(test))
            scored = None
        if scored is not None:
            out = scored[["issued_at", "trip_id", "stop_id", "ripple", "low", "high", "capmetro", "actual"]]
            out = out.assign(date=out["issued_at"].dt.tz_convert("America/Chicago").dt.strftime("%Y-%m-%d"))
            # one table, a `source` column: the Ripple-vs-CapMetro comparison is one SQL query
            long = pd.concat(
                [
                    out.rename(columns={"issued_at": "made_at", "ripple": "predicted"})
                    .drop(columns=["capmetro"]).assign(source="ripple"),
                    out.rename(columns={"issued_at": "made_at", "capmetro": "predicted"})
                    .drop(columns=["ripple"]).assign(source="capmetro", low=pd.NaT, high=pd.NaT),
                ],
                ignore_index=True,
            )
            lake.write_partitioned(long, "arrivals", args.lake)
    results["note"] = scope_note(results)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2, default=str))
    print(json.dumps(results, indent=2, default=str))


if __name__ == "__main__":
    main()
