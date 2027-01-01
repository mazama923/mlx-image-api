#!/usr/bin/env bash
# Weekly hygiene: rotate service logs > 10 MB, prune old generated images
# in the Hermes image cache (14 days), remove stale test artefacts.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"

for log in "$REPO"/logs/*.log; do
  [ -f "$log" ] || continue
  size=$(stat -f%z "$log" 2>/dev/null || echo 0)
  if [ "$size" -gt 10485760 ]; then
    mv "$log" "$log.$(date +%Y%m%d-%H%M%S).bak"
    : > "$log"
  fi
done

find "$HERMES_HOME/cache/images" "$HERMES_HOME/cache/generated" \
  -type f -mtime +14 -delete 2>/dev/null || true
