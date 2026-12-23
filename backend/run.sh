#!/usr/bin/env bash
# Build and run the read-only Ripple API: api/run.sh [export_dir] [port]
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf backend/build && javac -Xlint:all -Werror -d backend/build backend/src/ripple/*.java
exec java -cp backend/build ripple.ApiServer "${1:-data/export/v1}" "${2:-8080}"
