"""A recording must end at its deadline even when a feed's next fetch is a day away."""

import threading
import time

from recorder import recorder


def test_recording_ends_on_time_despite_a_daily_feed(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "record_once", lambda *a: None)
    rec = recorder.Recorder([recorder.Feed("daily", "http://unused.test", 86400, "zip")], tmp_path,
                            time.time() + 0.5)
    t = threading.Thread(target=rec.run, daemon=True)
    t.start()
    t.join(timeout=10)
    alive = t.is_alive()
    rec.stop.set()
    assert not alive
    assert rec.stats["daily"]["unchanged"] == 1
