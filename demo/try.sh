#!/usr/bin/env bash
# The same bad config change, made twice: once straight to Flagsmith, once through Schema Guard.
set -euo pipefail
cd "$(dirname "$0")"
exec python3 try.py "$@"
