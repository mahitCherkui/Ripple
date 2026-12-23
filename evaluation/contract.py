"""Check an export folder against the JSON Schemas in schemas/ (the data contract).

The schemas are standard JSON Schema (2020-12), so the website, the Java API and any other
consumer can validate against the same files. This module implements the subset they use
(type incl. null unions, required, properties, additionalProperties, items, enum, oneOf,
minimum/maximum, format date-time) so validation needs no extra dependency.

The hourly refresh runs this on the new export *before* swapping it in: a broken export
never reaches the website.

    python -m evaluation.contract data/export/v1
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
FILES = {  # export path (glob) -> schema
    "scoreboard.json": "scoreboard.schema.json",
    "stops.json": "stops.schema.json",
    "incidents.json": "incidents.schema.json",
    "live.json": "live.schema.json",
    "arrivals/*.json": "arrivals.schema.json",
}
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is(value, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    return isinstance(value, TYPES[t])


def errors(value, schema: dict, path: str = "$") -> list[str]:
    out: list[str] = []
    if "oneOf" in schema:
        matches = sum(not errors(value, s, path) for s in schema["oneOf"])
        return [] if matches == 1 else [f"{path}: matches {matches} of oneOf, need exactly 1"]
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(value, t) for t in types):
            return [f"{path}: expected {'/'.join(types)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{path}: {value} > maximum {schema['maximum']}")
    if schema.get("format") == "date-time" and isinstance(value, str):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            out.append(f"{path}: not an ISO 8601 date-time: {value!r}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        out += [f"{path}: missing required '{k}'" for k in schema.get("required", []) if k not in value]
        extra = schema.get("additionalProperties", True)
        for k, v in value.items():
            if k in props:
                out += errors(v, props[k], f"{path}.{k}")
            elif extra is False:
                out.append(f"{path}: unexpected property '{k}'")
            elif isinstance(extra, dict):
                out += errors(v, extra, f"{path}.{k}")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            out += errors(v, schema["items"], f"{path}[{i}]")
    return out


def check(export: Path, max_errors: int = 20) -> dict:
    report = {"files": 0, "errors": []}
    for pattern, schema_name in FILES.items():
        schema = json.loads((SCHEMAS / schema_name).read_text())
        for f in sorted(export.glob(pattern)):
            try:
                doc = json.loads(f.read_text())
            except FileNotFoundError:  # swapped away by the live loop mid-check
                continue
            report["files"] += 1
            for e in errors(doc, schema):
                if len(report["errors"]) < max_errors:
                    report["errors"].append(f"{f.relative_to(export)}: {e}")
    report["ok"] = report["files"] > 0 and not report["errors"]
    return report


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("export", type=Path, nargs="?", default=Path("data/export/v1"))
    args = ap.parse_args(argv)
    r = check(args.export)
    print(json.dumps(r, indent=1))
    sys.exit(0 if r["ok"] else 1)


if __name__ == "__main__":
    main()
