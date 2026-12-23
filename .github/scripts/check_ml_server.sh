#!/usr/bin/env bash
# Wait for the ML server and let it judge the failure picture from the docs.
set -euo pipefail
token=$1
backend=$2

python3 -m http.server 8099 --bind 127.0.0.1 --directory docs/images > /dev/null 2>&1 &
trap 'kill %1' EXIT
curl --retry 60 --retry-delay 2 --retry-all-errors -fsS http://127.0.0.1:3333/hc/
curl -fsS http://127.0.0.1:3333/api/status | tee /dev/stderr | grep -q "\"$backend\""
curl -fsS -H "Authorization: Bearer $token" \
  "http://127.0.0.1:3333/p/?img=http://127.0.0.1:8099/camera-spaghetti-failure.png" |
  tee /dev/stderr | grep -q '"failure"'
