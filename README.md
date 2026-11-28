# Flagsmith Schema Guard

[![CI](https://github.com/Manideep-2007-ok/flagsmith-schema-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/Manideep-2007-ok/flagsmith-schema-guard/actions/workflows/ci.yml)

Put a JSON Schema on a Flagsmith flag, and any value that breaks it is refused before it is saved:
from the dashboard, the API, the Flagsmith CLI, segment and identity overrides, variants, v2 versions.

Remote config is code that skips code review. Set `checkout_config` to `{"currency": "GBP"}` when the
payment provider only takes USD, EUR and INR, and Flagsmith saves it happily. Every customer's
checkout breaks a second later. Flagsmith users have asked for validation since 2022
([#1441](https://github.com/Flagsmith/flagsmith/issues/1441),
[#3457](https://github.com/Flagsmith/flagsmith/issues/3457),
[#6193](https://github.com/Flagsmith/flagsmith/issues/6193)), and a maintainer suggested JSON Schema in
#3457. This is that, working today on open-source, self-hosted Flagsmith, with no fork.

| | |
|---|---|
| Hackathon | WeMakeDevs × Flagsmith "Toggle Wars": Track 03 (build on open-source Flagsmith), Track 04 (agent skill) |
| Runs on | Flagsmith 2.295.2, open source, self-hosted. Free plan, no Enterprise features |
| Try it | `./demo/up.sh` (Docker only), then `./demo/try.sh` |
| Tests | Run in CI against a real Flagsmith: every write path (15 tests) and the dashboard in a browser (2). Plus 38 offline tests |
| Agent skill | [`skills/flagsmith-safe-config-change`](skills/flagsmith-safe-config-change/SKILL.md) |

![Checking a value as you type in the Flagsmith dashboard](docs/live-check.png)

## Try it in two minutes

You need Docker.

```bash
./demo/up.sh
```

That starts Flagsmith 2.295.2, puts Schema Guard in front of it, and seeds an "Acme" organisation with
four remote-config flags (one written in YAML), a segment override and an identity override, each flag
with a schema. It also starts Acme Coffee, a small shop that reads its checkout settings with the official Flagsmith
Python SDK.

| Address | What it is |
|---|---|
| http://localhost:8090 | The shop. `?user=priya` shows an identity override |
| http://localhost:8000 | Flagsmith dashboard and API, through Schema Guard. `up.sh` prints the login |
| http://localhost:8001 | Flagsmith directly, no guard. Only there to show what goes wrong |

Then run the scripted before/after:

```bash
./demo/try.sh
```

It makes the same change twice. Sent straight to Flagsmith, the change gets a 200 and the shop shows
"Checkout is down". Sent through Schema Guard, it gets a 400 saying
`"checkout_config" value: currency: 'GBP' is not one of ['USD', 'EUR', 'INR']` and the shop keeps
working. A valid change goes straight through. The last step writes a bad value behind the guard's
back and shows the flag turning Unhealthy in Flagsmith's own dashboard.

## How it works

```mermaid
flowchart LR
    D[Dashboard] --> G
    C[Flagsmith CLI] --> G
    A[Scripts, API, agents] --> G
    G[Schema Guard] -- valid writes, all reads --> F[(Flagsmith)]
    G -. 400 with the reason .-> D
    S[SDKs in your apps] --> F
    G -- re-check every N seconds --> H[Feature Health]
    H --> F
```

Schema Guard is a small reverse proxy (Python: the standard library, `jsonschema` and `pyyaml`) that sits where
people and tools reach Flagsmith's admin API and dashboard. Your apps' SDKs keep talking to Flagsmith
directly.

1. **The schema lives on the flag.** `schema-guard set checkout_config schema.json` stores the schema
   in the flag's metadata (custom fields), so it lives in Flagsmith with the flag, not in a side file.
   Before saving, `set` checks every value the flag serves today, in every environment, override and
   variant, and refuses a schema that live values already break.
2. **Every write is checked.** The guard knows each route that can store a flag value (table below),
   pulls the values out of the request and checks them against the flag's schema. Invalid: HTTP 400
   with one sentence saying where and what. Valid, or a flag without a schema: forwarded untouched.
3. **The dashboard checks as you type.** The guard adds a small script to the dashboard page. Under
   the value editor of a guarded flag it shows the rules in one line and checks the value while you
   type, so you see `✗ max_items: 'ten' is not of type 'integer'` before you press save. The check
   runs with your own dashboard login: the guard answers only if Flagsmith says you can read the flag.
   If a bad value is saved anyway, the refusal shows as a toast. Flagsmith 2.295.2 renders that error
   inside a tab you are not looking at; Flagsmith main fixed this after 2.295.2 shipped
   ([Flagsmith#9090](https://github.com/Flagsmith/flagsmith/pull/9090)).
4. **A backstop for writes it cannot see.** Django admin and file imports skip the API. With
   `SCHEMA_GUARD_SCAN_SECONDS` set, the guard re-checks every served value on a timer and reports to
   Flagsmith's Feature Health: the flag shows as Unhealthy, with the bad values listed, and turns
   Healthy again once they are fixed.

![A flag marked Unhealthy in Flagsmith's Feature Health by Schema Guard](docs/feature-health.png)

If the guard cannot tell which flag a write belongs to, or something inside it fails, it refuses the
write rather than guess.

### Write paths covered

Each row is a test in [`tests/test_live.py`](tests/test_live.py) that sends a bad value (refused,
nothing stored) and a good value (stored) through the guard to a real Flagsmith 2.295.2.

| Route | Used by |
|---|---|
| `PUT /environments/{key}/featurestates/{id}/` | dashboard value editor |
| `PATCH` same route, raw and typed values | API |
| `PATCH /api/__future__/environments/{key}/features/{id}/`, environment default | Flagsmith CLI v2 `flag update` |
| same route, `segment_overrides` | Flagsmith CLI v2 `--segment` |
| identity feature states, create and update | dashboard identity overrides, API |
| `POST /environments/{key}/featurestates/` with `feature_segment` | dashboard segment overrides |
| `/features/{id}/create-segment-override/` | dashboard |
| v2 versions: create, and edit a version's feature state | environments with feature versioning |
| multivariate options, create and update | dashboard variants |
| feature create with `initial_value`, and with a broken schema | dashboard, API |
| LaunchDarkly import (file imports are refused the same way; unit-tested) | refused while any flag has a schema (`SCHEMA_GUARD_ALLOW_IMPORTS=1` lets them through; run `scan` after) |
| reads, and flags without a schema | pass untouched |

## Using it on your own Flagsmith

```bash
pip install .                                        # or: uv tool install .
export FLAGSMITH_API_URL=http://localhost:8000       # your Flagsmith
export FLAGSMITH_API_KEY=<organisation API key>      # Organisation settings > API keys

schema-guard infer checkout_config > checkout.schema.json   # a draft from today's values
# edit it: enums, ranges, required keys
schema-guard set checkout_config checkout.schema.json
schema-guard serve --port 8080                       # point the dashboard, CLI and scripts here
```

Or as a container: `docker build -t schema-guard .`, run with `SCHEMA_GUARD_UPSTREAM` and
`FLAGSMITH_API_KEY` set. To make it the only door, publish the guard on the address people use and keep
Flagsmith's own port private. SDK traffic can go to either.

### YAML and TOML values

Flagsmith's editor lets you write a string value as JSON, YAML or TOML. Add `"x-format": "yaml"` (or
`"toml"`) to the schema and the value is parsed as that format before it is checked; the rest of the
schema describes the parsed document. `schema-guard infer <flag> --format yaml` drafts one. The demo's
`shipping_zones` flag is written this way.

### Commands

| Command | What it does | Changes anything |
|---|---|---|
| `serve` | run the gate | no |
| `set <flag> <file\|->` | attach a schema; refuses if live values break it (`--force` saves anyway) | yes |
| `show <flag>` | print the schema | no |
| `remove <flag>` | remove the schema | yes |
| `infer <flag> [--format yaml\|toml]` | draft a schema from every value the flag serves | no |
| `check <flag> <value\|->` | dry-run a value; exit 1 if invalid | no |
| `scan [--report-health]` | check every value every guarded flag serves; exit 1 if any are invalid; optionally report to Feature Health | only Feature Health events |

Every command except `serve` takes `--project` (id or name) and `--json`. Exit codes are 0 ok, 1 invalid, 2 error, so
`scan` works as a CI step.

### Settings

| Variable | Default | |
|---|---|---|
| `FLAGSMITH_API_URL` | `http://localhost:8000` | Flagsmith, for the CLI commands |
| `FLAGSMITH_API_KEY` | | organisation API key; the Flagsmith CLI's `FLAGSMITH_API_KEY_<host>_<port>` works too |
| `SCHEMA_GUARD_UPSTREAM` | `FLAGSMITH_API_URL` | where `serve` forwards to |
| `SCHEMA_GUARD_PORT` | `8080` | |
| `SCHEMA_GUARD_CACHE_SECONDS` | `5` | oldest schema copy a write is checked against; a schema saved through the guard applies at once |
| `SCHEMA_GUARD_SCAN_SECONDS` | `0` (off) | re-check every served value and report to Feature Health |
| `SCHEMA_GUARD_ALLOW_IMPORTS` | off | let file imports through while flags are guarded |
| `SCHEMA_GUARD_PROJECT` | all | limit the periodic scan to one project |

## How Flagsmith is used

| Flagsmith feature | Role here |
|---|---|
| Remote config values (string, integer, boolean) | what gets validated; JSON stored as a string is parsed first |
| Metadata (custom fields) | where each flag's schema lives. The API works on the free plan; only the dashboard UI for it is Enterprise |
| Environments, segment and identity overrides, variants, v2 versions | every place a value can live is checked on write and by `scan` |
| Feature Health, webhook provider | flags serving invalid values show as Unhealthy, with the reasons |
| Organisation API keys | how the guard reads flags and schemas |
| Flagsmith CLI v2 | works through the guard unchanged and prints the guard's reason on a refusal |
| Dashboard value editors (environment, segment and identity) | the rules and a live check appear under each one |
| Python SDK | how the demo shop reads its config |

## Agent skill (Track 04)

[`skills/flagsmith-safe-config-change`](skills/flagsmith-safe-config-change/SKILL.md) teaches an agent to
change remote config the careful way: read the schema and the current value, make the smallest edit,
dry-run it with `schema-guard check`, show the person a before/after and wait for a yes, then write
with the Flagsmith CLI and read it back. When the request itself breaks the schema (GBP above), the
agent explains what the schema allows and why, instead of loosening it.

We ran three realistic requests with and without the skill, twice (the second time on a fresh clone).
Both times: with it, 12 of 12 checks passed and tasks took about 60 s on average; without it, 10 of 12
and about 100 s. The miss that matters: asked to
"add upi for the wholesale segment in prod", the agent without the skill changed Production without
asking. Details in [`docs/skill-eval.md`](docs/skill-eval.md).

## Why build this

LaunchDarkly (since June 2026), Statsig and AWS AppConfig validate remote config against a schema.
GrowthBook does on its Enterprise plan. Unleash closed its request
([Unleash/unleash#4350](https://github.com/Unleash/unleash/issues/4350)) and ConfigCat checks JSON syntax
only. None of the open-source flag servers we looked at validates values against a schema, and
Flagsmith has no hook that runs before a value is saved, so the check has to sit in front.

Bad config is behind some of the largest recent outages. Cloudflare's 18 November 2025 outage began with
a generated feature file that doubled past a limit its proxy assumed
([postmortem](https://blog.cloudflare.com/18-november-2025-outage/)). Google Cloud's 12 June 2025
incident began with a policy containing blank fields
([incident report](https://status.cloud.google.com/incidents/ow5i3PPK96RduMcb1SsW)). A flag value is a
smaller blast radius, but it is the same kind of failure.

## Limits

- The guard only stops writes that go through it. Writes straight to Flagsmith, Django admin and
  imports are caught afterwards by `scan` and Feature Health, not prevented.
- Schemas are recognised by content (a JSON object with `"$schema"` in the flag's metadata), because
  Flagsmith 2.295.2 returns HTTP 500 when an API key lists metadata field names.
- The guard caches schemas and never checks a write against a copy older than
  `SCHEMA_GUARD_CACHE_SECONDS`, so a schema saved straight to Flagsmith (not through the guard)
  applies within that time. A background thread reloads the copy every half of that, so writes do not
  wait for the reload; the cost is one listing of every flag per reload. Measured on a fresh clone
  with 1,004 flags, 30 writes each: a guarded write took a median 0.42 s against 0.22 s direct, and a
  bad write was still refused.
- Change requests (approval before publishing) are not in the open-source build, so the check happens on save.
- Tested on Flagsmith 2.295.2. A write route added in a later version would pass unchecked until it is
  added here; `tests/test_live.py` is the thing to run after upgrading.

## Development

```bash
uv sync
uv run pytest tests/test_units.py            # offline
./demo/up.sh
SG_LIVE=1 SG_FLAGSMITH=http://localhost:8001 SG_GATE=http://localhost:8000 \
  SG_API_KEY=$(python3 -c "import json;print(json.load(open('demo/.state.json'))['master_api_key'])") \
  uv run pytest tests/test_live.py           # against a real Flagsmith
uv run --with playwright python -m playwright install chromium
SG_DASHBOARD=1 uv run --with playwright python -m pytest tests/test_dashboard.py   # the dashboard, in a browser
```

BSD-3-Clause, the same license as Flagsmith.
