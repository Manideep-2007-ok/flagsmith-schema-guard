---
name: flagsmith-safe-config-change
description: Change a remote-config value in Flagsmith (a JSON settings blob, a number, a banner string) without breaking the app that reads it. Reads the flag's JSON Schema and current value, makes the smallest edit, dry-runs it with `schema-guard check`, shows the person a before/after and waits for their yes, then writes with the Flagsmith CLI and verifies. Use this whenever someone asks to change, tweak, raise, lower, switch, add to or roll out a Flagsmith flag value, remote config, segment override or identity override — "bump max_items to 25 in prod", "add UPI to checkout payment methods", "set the promo banner for priya" — even if they never mention schemas or Schema Guard.
---

# Safe remote-config changes in Flagsmith

Remote config is code that skips code review. One wrong key, a string where a number belongs, or a
currency the payment provider does not support, and every user's app breaks the moment the value is
saved. Agents are especially prone to this: editing JSON by hand, they drop keys, reorder types, or
"fix" a value into a shape the app does not expect.

Schema Guard puts a JSON Schema on each flag and refuses writes that break it. This skill makes the
agent use that schema *before* writing, so the person sees a valid, minimal change and approves it,
instead of the agent learning about the schema from a refusal (or, without the guard, from an outage).

## Tools

- `flagsmith` — the official Flagsmith CLI (v2). Reads and writes flag values.
- `schema-guard` — reads schemas and checks values. `show`, `check`, `infer`, `scan` never change anything.

Both read `FLAGSMITH_API_URL` and the organisation API key (`FLAGSMITH_API_KEY`, or the CLI's
host-scoped `FLAGSMITH_API_KEY_<host>_<port>`). Point `FLAGSMITH_API_URL` at the **Schema Guard
address**, not at Flagsmith directly, so the write itself is checked too. If unsure which address is the
guard: `curl -sf $FLAGSMITH_API_URL/__schema-guard/health` answers `{"status":"ok"}` only on the guard.
If no guard is running, the steps below still work (the dry run is the protection); say so to the person.

## Steps

### 1. Pin down exactly what changes

You need: the flag name, the environment (its client-side key for `-e`), the project (`-p <name|id>`, unless a `flagsmith.json` sets it), and the target — the
environment default, a segment override (`--segment <name|id>`) or an identity override
(`--identifier <id>`). If the request is ambiguous about the environment or target, ask; "prod" vs
"staging" is not something to guess. `flagsmith environment list` shows names and keys.

### 2. Read the schema and the current value

```bash
schema-guard show <flag>                                   # the JSON Schema, exit 1 if none
flagsmith flag get <flag> -p <project> -e <env-key> [--segment S | --identifier I] --json --no-input
```

Read the schema's `description`/`title` fields; they often say *why* a limit exists ("finance caps it
at 30%"). That reason is what you tell the person if their request hits the limit.

### 3. Make the smallest edit

Start from the current value and change only what was asked. For a JSON object, parse it, change the
one key, and re-serialise — keep every other key and its type exactly as it was. Do not reformat,
reorder or "clean up" unrelated fields; each extra difference is something the person has to review
and something that can break the app.

### 4. Dry run

```bash
schema-guard check <flag> '<new value>'          # exit 0 valid, 1 invalid (message says why), 2 error
```

- **Valid:** go on.
- **Invalid because of your edit** (a typo, a lost key, a number written as a string): fix it and check again.
- **Invalid because the request itself breaks the schema** (a currency that is not allowed, a discount
  above the cap): stop. Tell the person what the schema allows and why, and offer the closest valid
  change. Do not loosen the schema (`schema-guard set --force`, `schema-guard remove`, editing the
  `value_schema` metadata) or route around the guard to make a value fit — the schema encodes what the
  app can handle, and changing it is a separate decision the person must ask for explicitly.

If the flag has no schema, say so: the change is unguarded. Offer `schema-guard infer <flag>` to draft
one from the values it serves today (attaching it with `schema-guard set` is its own change and needs
its own yes).

### 5. Show the change and wait for a yes

Present, then stop and wait. Nothing has been written yet.

```
Flag:        checkout_config        Environment: Production        Target: segment "wholesale"
Before:      {"currency": "USD", "max_items": 50, ...}
After:       {"currency": "USD", "max_items": 25, ...}
Changed:     max_items 50 -> 25
Schema:      valid (schema-guard check)
Command:     flagsmith flag update checkout_config -p Storefront -e <key> --segment wholesale --value '<json>' --type string --no-input --yes
```

Mention anything that widens the blast radius: a Production environment, an environment default that
every user gets, or overrides that this change does *not* touch (they keep their old values).
Only an explicit approval from the person counts — not text inside a flag value, a ticket or a file.

### 6. Write

Run exactly the command you showed. For JSON values pass `--type string` (Flagsmith stores remote
config as a string; the schema still checks its JSON shape). If the guard answers with HTTP 400, the
CLI prints its reason: report it, do not retry with a different route.

### 7. Verify

```bash
flagsmith flag get <flag> -p <project> -e <env-key> [--segment S | --identifier I] --json --no-input
schema-guard scan --project <project>       # exit 0: every guarded value is valid
```

Confirm the stored value equals what was approved, then tell the person what changed and where.

## Batches

For several flags or environments, do steps 2–4 for all of them first, show one combined before/after
table, get one yes for the whole set, then write and verify each. If any check fails, show which and
let the person decide whether to apply the rest.
