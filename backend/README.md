# backend/ (Java 21, Spring Boot, Stage 4)

The public API. **Not started yet.** Until it exists, `python -m evaluation.export` writes
static JSON with exactly the shapes the API will return, and the website reads those.

| Endpoint | Static file today |
|---|---|
| `GET /v1/arrivals/{stop}` | `data/export/v1/arrivals/{stop}.json` |
| `GET /v1/incidents` | `data/export/v1/incidents.json` |
| `GET /v1/speeds?area=` | `data/export/v1/speeds.geojson` |
| `GET /v1/forecast/{segment}` | `data/export/v1/forecast/{segment with : replaced by _}.json` |
| `GET /v1/scoreboard` | `data/export/v1/scoreboard.json` |
| `GET /v1/stream` | (server-sent events; Stage 4) |

This machine has Java 11. Spring Boot 3 needs Java 17+, and the plan says 21
(`brew install openjdk@21` or https://adoptium.net).
