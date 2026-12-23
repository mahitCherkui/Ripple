# Ripple's Python side: recorder, hourly training refresh, and the 15 s live loop.
# One image, three services (see docker-compose.yml); they share /app/data.
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PY=python PIP_NO_CACHE_DIR=1
WORKDIR /app

# dependencies first, so code edits don't reinstall them
COPY pyproject.toml README.md ./
RUN mkdir -p recorder pipeline models evaluation \
 && touch recorder/__init__.py pipeline/__init__.py models/__init__.py evaluation/__init__.py \
 && pip install . && pip uninstall -y ripple

COPY recorder recorder
COPY pipeline pipeline
COPY models models
COPY evaluation evaluation
COPY scripts scripts
COPY schemas schemas
COPY docs/results docs/results
RUN pip install --no-deps . \
 && useradd --create-home --uid 10001 ripple && mkdir -p data && chown -R ripple /app
USER ripple

# default: the live serving loop; compose overrides the command per service
CMD ["python", "-m", "evaluation.live"]
