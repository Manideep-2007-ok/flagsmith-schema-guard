#!/usr/bin/env bash
# One command: Flagsmith 2.295.2 + Schema Guard + the Acme Coffee shop, seeded with guarded flags.
#   ./demo/up.sh            start (and seed on first run)
#   ./demo/up.sh --reset    wipe the demo data first
# Needs only Docker. Ports: GUARD_PORT (8000), FLAGSMITH_DIRECT_PORT (8001), SHOP_PORT (8090).
set -euo pipefail
cd "$(dirname "$0")"
export UID

if [[ "${1:-}" == "--reset" ]]; then
  docker compose --profile seed down -v --remove-orphans
  rm -f .state.json .demo.env
fi

echo "Starting Flagsmith ${FLAGSMITH_VERSION:-2.295.2} ..."
docker compose up -d --quiet-pull postgres migrate-db flagsmith flagsmith-task-processor
docker compose --profile seed build --quiet seed guard shop
docker compose --profile seed run --rm seed
docker compose up -d --force-recreate guard shop

for _ in $(seq 1 60); do
  curl -sf "http://localhost:${GUARD_PORT:-8000}/__schema-guard/health" >/dev/null && break
  sleep 1
done

python3 - <<'PY'
import json, os
s = json.load(open(".state.json"))
g, d, shop = (os.environ.get(k, v) for k, v in (("GUARD_PORT", "8000"), ("FLAGSMITH_DIRECT_PORT", "8001"), ("SHOP_PORT", "8090")))
print(f"""
Ready.
  Shop                   http://localhost:{shop}            (?user=priya shows an identity override)
  Flagsmith + guard      http://localhost:{g}            log in as {s['email']} / {s['password']}
  Flagsmith, no guard    http://localhost:{d}            (only to show what goes wrong)

Try it:  ./demo/try.sh
CLI:     export FLAGSMITH_API_URL=http://localhost:{g} FLAGSMITH_API_KEY={s['master_api_key']}
""")
PY
