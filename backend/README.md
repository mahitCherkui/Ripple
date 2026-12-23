# backend/ (read-only HTTP API, Java)

A small, dependency-free Java server (JDK `com.sun.net.httpserver`, builds on Java 11+) over
the export folder that the Python side writes. It only reads, so it can be restarted or
scaled out without touching training or serving.

```bash
backend/run.sh                      # build and serve data/export/v1 on :8080
docker build -f backend/Dockerfile -t ripple-api .
```

| Endpoint | Returns |
|---|---|
| `GET /v1/health` | live loop status + freshness; 503 if the live loop is stale (> 120 s) |
| `GET /v1/stops` | all stops |
| `GET /v1/stops/nearby?lat=&lon=&radius_m=&limit=` | nearest stops (grid index, haversine) |
| `GET /v1/stops/{stop}/arrivals`, `GET /v1/arrivals/{stop}` | next buses: Ripple vs CapMetro + 80% range |
| `GET /v1/incidents` | active crashes with expected clear time |
| `GET /v1/speeds` | street speeds now (GeoJSON) |
| `GET /v1/forecast/{segment}` | speed forecast for one street segment |
| `GET /v1/scoreboard` | held-out accuracy vs CapMetro |
| `GET /v1/stream` | server-sent events: one `tick` per live update (~15 s) |
| `GET /metrics` | Prometheus: requests by route and status, latency histogram |

Every response has CORS for GETs; files carry an ETag and answer `If-None-Match` with 304;
bodies over 1 KB are gzipped when accepted. Stop ids are validated against a strict
pattern before touching the disk. Measured on a laptop: nearest-stop queries average
0.15 ms server time, 99.95% under 5 ms (2,000 requests, 16 parallel clients).

The response shapes are the JSON Schemas in `schemas/`; the hourly refresh refuses to
publish an export that breaks them (`python -m evaluation.contract`). A Spring Boot port
(the plan's original choice, Java 17+) can reuse the same schemas and tests.
