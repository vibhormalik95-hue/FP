#!/usr/bin/env sh
# Download the KuaiRec assets (CC BY-SA 4.0) from the GitHub Release and verify every SHA-256.
cd "$(dirname "$0")" || exit 1
for py in .venv/bin/python .venv/Scripts/python.exe python3 python; do
  if command -v "$py" >/dev/null 2>&1 || [ -x "$py" ]; then exec "$py" scripts/fetch_assets.py "$@"; fi
done
echo "No Python found: create .venv first (see docs/REPRODUCE.md)." >&2
exit 1
