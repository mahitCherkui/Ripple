import numpy as np
import pandas as pd

from models.arrival_ml import active_incidents, crash_on_path


def test_crash_flags_its_stop_and_every_stop_after_it():
    # stops going north every ~300 m; crash next to the 3rd stop
    lat = 30.0 + np.arange(6) * 0.0027
    lon = np.full(6, -97.7)
    active = pd.DataFrame({"lat": [lat[2] + 0.0003], "lon": [-97.7]})
    assert crash_on_path(lat, lon, active).tolist() == [0, 0, 1, 1, 1, 1]


def test_no_active_crash_means_zero():
    lat, lon = np.array([30.0, 30.01]), np.array([-97.7, -97.7])
    assert crash_on_path(lat, lon, pd.DataFrame(columns=["lat", "lon"])).tolist() == [0, 0]


def test_active_incidents_uses_only_versions_spanning_t():
    t = pd.Timestamp("2026-12-18 01:00", tz="UTC")
    inc = pd.DataFrame({
        "lat": [30.0, 30.1, 30.2, 30.3],
        "lon": [-97.7] * 4,
        "first_seen": pd.to_datetime(["2026-12-18 00:50", "2026-12-18 01:05",
                                      "2026-12-18 00:30", "2026-12-18 00:55"], utc=True),
        "last_seen": pd.to_datetime(["2026-12-18 01:10", "2026-12-18 01:20",
                                     "2026-12-18 00:45", "2026-12-18 01:30"], utc=True),
        "status": ["ACTIVE", "ACTIVE", "ACTIVE", "ARCHIVED"],
    })
    # only the first: the 2nd appears after t (future), the 3rd was gone, the 4th not active
    assert active_incidents(inc, t)["lat"].tolist() == [30.0]
