PY ?= .venv/bin/python

.PHONY: setup check record build score ablate export duration crashes sample demo eda test lint results impact forecast health live refresh api drift contract web engine-build engine delay-model benchmark benchmark-routing benchmark-ingestion benchmark-predictions benchmark-simulation benchmark-load benchmark-report

setup:            ## create the virtualenv and install everything
	python3 -m venv .venv
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -e ".[dev,gnn,streets]"

check:            ## fetch every live feed once and validate it
	$(PY) -m recorder.recorder --check

record:           ## record all feeds until stopped (Ctrl-C)
	$(PY) -m recorder.recorder

build:            ## raw snapshots -> lake tables, segments, speeds, actual arrivals
	$(PY) -m pipeline.build

score:            ## CapMetro error + Ripple vs CapMetro head-to-head
	$(PY) -m evaluation.score_arrivals

ablate:           ## remove one input at a time from the arrival model
	$(PY) -m evaluation.ablation

export:           ## write the JSON the website reads (data/export/v1)
	$(PY) -m evaluation.export

crashes:          ## download the full crash history (~500k reports)
	$(PY) scripts/download_crash_history.py

duration: crashes ## train and score the crash-duration models
	$(PY) -m models.duration

sample:           ## rebuild the committed one-hour sample from data/raw
	$(PY) scripts/make_sample.py

demo:             ## everything, offline, on the committed sample
	$(PY) -m pipeline.build --raw data/sample/raw --lake data/lake-sample
	$(PY) -m evaluation.score_arrivals --raw data/sample/raw --lake data/lake-sample --out data/lake-sample/arrivals.json \
		--model data/lake-sample/arrival_gbm.pkl
	$(PY) -m evaluation.export --raw data/sample/raw --lake data/lake-sample --results data/lake-sample/arrivals.json \
		--arrival-model data/lake-sample/arrival_gbm.pkl --out data/lake-sample/export

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

eda:              ## chart the crash history (docs/img)
	$(PY) scripts/crash_eda.py

live:  ## serve arrivals every 15 s from the newest snapshots (run beside `make record`)
	$(PY) -m evaluation.live

refresh:  ## rebuild, retrain, rescore and re-export every hour
	scripts/refresh_loop.sh 60 24

api:  ## build and run the Java API over data/export/v1 on :8080
	backend/run.sh

drift:  ## newest hour vs the rest: input PSI and lead over CapMetro
	$(PY) -m evaluation.drift

contract:  ## validate data/export/v1 against schemas/
	$(PY) -m evaluation.contract data/export/v1

web:  ## the website on live data from the Java API (run `make api` in another terminal)
	cd web && NEXT_PUBLIC_RIPPLE_DATA_URL=http://localhost:8080/v1 npm run dev

RIPPLE = engine/build/ripple

engine-build:
	cd engine && go build -o build/ripple ./cmd/ripple

delay-model:  ## refit how delays grow, for the engine
	$(PY) -m models.delay_growth --out data/engine/delay_model.json --arrivals data/engine/arrivals.csv

engine: engine-build  ## routing, simulation and live stream on :8090 (run beside `make record`)
	$(RIPPLE) serve

# Areas run one after another on purpose: side by side they would slow each other down.
benchmark: benchmark-routing benchmark-ingestion benchmark-predictions benchmark-simulation benchmark-load benchmark-report  ## measure everything (about two minutes)

benchmark-routing: engine-build  ## RAPTOR vs Connection Scan vs Dijkstra
	$(RIPPLE) bench -only routing

benchmark-ingestion: engine-build  ## decode and store every recorded snapshot, then crash and recover
	$(RIPPLE) bench -only ingestion

benchmark-predictions: engine-build  ## accuracy on the held-out day, then speed
	$(PY) -m models.delay_growth --train 2026-12-17 2026-12-18 --out data/engine/delay_backtest.json
	$(RIPPLE) backtest -journeys 8000
	$(RIPPLE) bench -only predictions

benchmark-simulation: engine-build  ## 180 disruptions, full rerun vs affected trips only
	$(RIPPLE) bench -only simulation

benchmark-load: engine-build  ## 1,500 synthetic users and 1,000 live streams
	$(RIPPLE) bench -only load

benchmark-report:  ## docs/benchmarks.md and its charts from the saved results
	$(PY) scripts/benchmark_report.py
