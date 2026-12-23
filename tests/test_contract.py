import json

from evaluation.contract import SCHEMAS, check, errors

ARR = json.loads((SCHEMAS / "arrivals.schema.json").read_text())


def _stop(**arrival):
    a = {"trip_id": "t", "route_id": "1", "stop_id": "s", "headsign": None, "scheduled": "2026-12-18T07:01:23Z",
         "ripple": {"predicted": "2026-12-18T07:01:32Z", "low": None, "high": None},
         "capmetro_predicted": None, "crash_ahead": None, "suggestion": None, "model": "trained", **arrival}
    return {"stop_id": "s", "stop_name": "x", "generated_at": "2026-12-18T06:52:57Z", "data_age_s": 3.0,
            "data_late": False, "arrivals": [a]}


def test_valid_stop_passes():
    assert errors(_stop(), ARR) == []
    assert errors(_stop(crash_ahead={"incident_id": "i", "extra_min": 4.5}), ARR) == []


def test_contract_breaks_are_caught():
    assert any("missing required 'ripple'" in e for e in errors(
        {**_stop(), "arrivals": [{k: v for k, v in _stop()["arrivals"][0].items() if k != "ripple"}]}, ARR))
    assert any("not in" in e for e in errors(_stop(model="magic"), ARR))
    assert any("date-time" in e for e in errors(_stop(scheduled="7:01 pm"), ARR))
    assert any("oneOf" in e for e in errors(_stop(crash_ahead="yes"), ARR))


def test_check_folder(tmp_path):
    (tmp_path / "arrivals").mkdir()
    (tmp_path / "arrivals" / "s.json").write_text(json.dumps(_stop()))
    assert check(tmp_path)["ok"]
    (tmp_path / "stops.json").write_text(json.dumps([{"stop_id": "s", "stop_name": "x", "lat": 0, "lon": 0}]))
    r = check(tmp_path)
    assert not r["ok"] and any("minimum" in e for e in r["errors"])  # a stop outside Austin
    assert not check(tmp_path / "empty")["ok"]  # nothing exported is a failure, not a pass
