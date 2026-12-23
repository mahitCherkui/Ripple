# infra/ (Docker)

```bash
docker compose -f infra/docker-compose.yml up -d --build
```

| Service | Image | Does |
|---|---|---|
| `recorder` | `Dockerfile` | saves every public feed, raw, forever |
| `refresh` | `Dockerfile` | training: rebuild, tune, retrain (registry decides promotion), score, drift, export, hourly |
| `live` | `Dockerfile` | serving: arrivals every 15 s from the newest snapshots, logged to the ledger |
| `api` | `backend/Dockerfile` | read-only HTTP API on :8080, with a health check |

All share `../data` (the API mounts it read-only); both images run as a non-root user. CI
builds both images and smoke-tests the API container on every push (Docker is not
installed on the development laptop, so CI is where the images are verified).

Next (Stage 4): one small cloud VM running this compose file, snapshots backed up to object
storage, so recording no longer depends on a laptop staying open.
