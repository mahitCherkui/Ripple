"""The Java API, end to end: compile, start on a tiny export, call every endpoint."""

import gzip
import json
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("javac") is None, reason="no JDK")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    root = tmp_path_factory.mktemp("export")
    build = tmp_path_factory.mktemp("build")
    stops = [{"stop_id": "A1", "stop_name": "Congress/6th", "lat": 30.2686, "lon": -97.7428},
             {"stop_id": "B2", "stop_name": "Far Away", "lat": 30.40, "lon": -97.70}]
    stops += [{"stop_id": f"Z{i}", "stop_name": "x" * 80, "lat": 30.1 + i * 1e-4, "lon": -97.9} for i in range(40)]
    (root / "stops.json").write_text(json.dumps(stops))
    (root / "arrivals").mkdir()
    (root / "arrivals" / "A1.json").write_text(json.dumps({"stop_id": "A1", "arrivals": [{"trip_id": "t"}]}))
    (root / "live.json").write_text(json.dumps({"generated_at": "x", "status": "ok"}))
    (root / "scoreboard.json").write_text(json.dumps({"by_horizon": []}))
    sources = [str(f) for f in (ROOT / "backend/src/ripple").glob("*.java")]
    subprocess.run(["javac", "-Xlint:all", "-Werror", "-d", str(build), *sources], check=True)
    port = _free_port()
    (root / "forecast").mkdir()
    (root / "forecast" / "seg_1.json").write_text(json.dumps({"segment_id": "seg:1"}))
    (root / "speeds.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": []}))
    proc = subprocess.Popen(["java", "-Dripple.streamMaxS=2", "-cp", str(build), "ripple.ApiServer", str(root),
                             str(port)],
                            stdout=subprocess.PIPE, text=True)
    assert "ripple api on" in proc.stdout.readline()
    yield f"http://127.0.0.1:{port}"
    proc.terminate()
    proc.wait(timeout=10)


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def test_health_and_files(api):
    s, _, body = get(api + "/v1/health")
    assert s == 200 and json.loads(body)["stops_indexed"] == 42
    s, h, body = get(api + "/v1/stops/A1/arrivals")
    assert s == 200 and json.loads(body)["arrivals"][0]["trip_id"] == "t"
    assert h["access-control-allow-origin"] == "*"
    s, _, _ = get(api + "/v1/stops/A1/arrivals", {"If-None-Match": h["etag"]})
    assert s == 304


def test_stop_without_buses_and_unknown_stop(api):
    s, _, body = get(api + "/v1/stops/B2/arrivals")
    assert s == 200 and json.loads(body)["arrivals"] == []
    assert get(api + "/v1/stops/NOPE/arrivals")[0] == 404
    assert get(api + "/v1/stops/..%2F..%2Fetc/arrivals")[0] in (400, 404)
    assert get(api + "/v1/incidents")[0] == 404  # not exported in this fixture


def test_nearby_ranks_by_distance_and_validates(api):
    s, _, body = get(api + "/v1/stops/nearby?lat=30.2672&lon=-97.7431&radius_m=500")
    hits = json.loads(body)["stops"]
    assert s == 200 and [h["stop_id"] for h in hits] == ["A1"] and 100 < hits[0]["distance_m"] < 250
    assert get(api + "/v1/stops/nearby?lat=30.1&lon=-97.9&radius_m=5000&limit=3")[2].count(b"stop_id") == 3
    assert get(api + "/v1/stops/nearby?lat=abc&lon=1")[0] == 400
    assert get(api + "/v1/stops/nearby?lat=30&lon=-97&radius_m=99999")[0] == 400


def test_gzip_and_metrics(api):
    s, h, body = get(api + "/v1/stops", {"Accept-Encoding": "gzip"})
    assert h.get("content-encoding") == "gzip" and len(json.loads(gzip.decompress(body))) == 42
    time.sleep(0.05)
    m = get(api + "/metrics")[2].decode()
    assert 'ripple_api_requests_total{route="nearby",status="400"}' in m
    assert "ripple_api_request_seconds_bucket" in m


def test_plan_endpoints(api):
    assert json.loads(get(api + "/v1/arrivals/A1")[2])["stop_id"] == "A1"  # alias
    s, h, body = get(api + "/v1/forecast/seg:1")  # ':' in ids maps to '_' in file names
    assert s == 200 and json.loads(body)["segment_id"] == "seg:1"
    s, h, _ = get(api + "/v1/speeds")
    assert s == 200 and h["content-type"].startswith("application/geo+json")


def test_stream_pushes_live_ticks(api):
    with urllib.request.urlopen(api + "/v1/stream", timeout=10) as r:  # server ends it after 2 s
        assert r.headers["Content-Type"] == "text/event-stream"
        text = r.read().decode()
    assert "event: tick" in text and '"status": "ok"' in text


def test_website_file_layout(api):
    """The site fetches `${base}/stops.json`, `arrivals/{id}.json`, ...: the API serves those paths."""
    assert len(json.loads(get(api + "/v1/stops.json")[2])) == 42
    assert json.loads(get(api + "/v1/arrivals/A1.json")[2])["arrivals"][0]["trip_id"] == "t"
    assert json.loads(get(api + "/v1/arrivals/B2.json")[2])["arrivals"] == []  # real stop, no bus now
    assert json.loads(get(api + "/v1/forecast/seg_1.json")[2])["segment_id"] == "seg:1"
    assert get(api + "/v1/speeds.geojson")[0] == 200
    assert get(api + "/v1/..%2Fsecret.json")[0] == 404
    assert get(api + "/v1/arrivals/x/../../etc.json")[0] == 404
