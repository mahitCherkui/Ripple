PY ?= .venv/bin/python

.PHONY: setup check record build score ablate export duration crashes sample demo eda test lint results impact forecast health live refresh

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
