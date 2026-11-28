"""Seed the demo Flagsmith: an admin, the "Acme" organisation, a Storefront project with Development and
Production, three remote-config flags the shop reads, overrides, and a JSON Schema on each flag.

Runs inside the Schema Guard image (demo/up.sh does this). Writes demo/.state.json (login) and
demo/.demo.env (keys for the guard and the shop), both git-ignored and private.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from pathlib import Path

from schema_guard.flagsmith import Client
from schema_guard.ops import find_feature, set_schema

HERE = Path(__file__).resolve().parent
STATE, ENV_OUT = HERE / ".state.json", HERE / ".demo.env"
BASE = os.environ.get("FLAGSMITH_API_URL", "http://flagsmith:8000")
EMAIL = "admin@acme.local"

CHECKOUT = {"currency": "USD", "max_items": 10, "free_shipping_over": 50, "payment_methods": ["card", "paypal"]}
FLAGS = [
    ("checkout_config", json.dumps(CHECKOUT), "Checkout settings the shop reads on every page load."),
    ("promo_banner", "Free shipping on orders over $50", "Banner above the checkout."),
    ("discount_percent", 10, "Site-wide discount in percent."),
    ("shipping_zones", "zones:\n  - name: Domestic\n    days: 3\n  - name: International\n    days: 10\n",
     "Delivery estimates per zone (YAML)."),
]


def call(c: Client, method: str, path: str, body=None, ok=(200, 201, 204)):
    code, out = c.request(method, path, body)
    if ok and code not in ok:
        sys.exit(f"{method} {path} -> HTTP {code}: {str(out)[:300]}")
    return out


def wait() -> None:
    c = Client(BASE, None)
    for _ in range(100):
        try:
            if c.request("GET", "health/liveness/")[0] == 200:
                return
        except Exception:
            pass
        time.sleep(3)
    sys.exit(f"Flagsmith did not come up at {BASE}")


def private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def main() -> None:
    wait()
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if state.get("master_api_key"):
        print("Already seeded (demo/up.sh --reset starts over).")
        return
    password = state.get("password") or secrets.token_urlsafe(12)
    code, tok = Client(BASE, None).request("POST", "api/v1/auth/users/", {
        "email": EMAIL, "password": password, "re_password": password, "first_name": "Acme", "last_name": "Admin",
        "sign_up_type": "NO_INVITE"})
    if code not in (200, 201):
        sys.exit(f"sign-up failed (HTTP {code}): {tok}")
    c = Client(BASE, tok["key"], scheme="Token")

    org = call(c, "POST", "api/v1/organisations/", {"name": "Acme"})
    proj = call(c, "POST", "api/v1/projects/", {"name": "Storefront", "organisation": org["id"]})
    pid = proj["id"]
    envs = {e["name"]: e for e in c.pages(f"api/v1/environments/?project={pid}")}
    for name in ("Development", "Production"):
        if name not in envs:
            envs[name] = call(c, "POST", "api/v1/environments/", {"name": name, "project": pid})
    key = call(c, "POST", f"api/v1/organisations/{org['id']}/master-api-keys/", {"name": "schema-guard", "is_admin": True})
    c = Client(BASE, key["key"])

    feats = {}
    for name, value, desc in FLAGS:
        feats[name] = call(c, "POST", f"api/v1/projects/{pid}/features/",
                           {"name": name, "initial_value": value, "default_enabled": True, "description": desc})

    # A segment override and an identity override, so the schema covers every place a value lives.
    prod = envs["Production"]
    seg = call(c, "POST", f"api/v1/projects/{pid}/segments/", {
        "name": "wholesale", "project": pid,
        "rules": [{"type": "ALL", "rules": [{"type": "ANY", "rules": [], "conditions": [
            {"operator": "EQUAL", "property": "plan", "value": "wholesale"}]}]}]})
    fseg = call(c, "POST", "api/v1/features/feature-segments/",
                {"feature": feats["checkout_config"]["id"], "segment": seg["id"], "environment": prod["id"]})
    call(c, "POST", f"api/v1/environments/{prod['api_key']}/featurestates/", {
        "feature": feats["checkout_config"]["id"], "feature_segment": fseg["id"], "enabled": True,
        "feature_state_value": json.dumps(dict(CHECKOUT, max_items=50))})
    ident = call(c, "POST", f"api/v1/environments/{prod['api_key']}/identities/", {"identifier": "priya"})
    call(c, "POST", f"api/v1/environments/{prod['api_key']}/identities/{ident['id']}/featurestates/", {
        "feature": feats["checkout_config"]["id"], "enabled": True,
        "feature_state_value": json.dumps(dict(CHECKOUT, currency="INR", payment_methods=["upi", "card"]))})

    for name, _, _ in FLAGS:
        schema = json.loads((HERE / "schemas" / f"{name}.schema.json").read_text())
        bad = set_schema(c, find_feature(c, name, str(pid)), schema)
        if bad:
            sys.exit(f"seed values break the {name} schema: {bad}")

    state = {"email": EMAIL, "password": password, "organisation": org["id"], "project": pid,
             "environment_key": prod["api_key"], "master_api_key": key["key"]}
    private(STATE, json.dumps(state, indent=2))
    private(ENV_OUT, f"FLAGSMITH_API_KEY={key['key']}\nSHOP_ENVIRONMENT_KEY={prod['api_key']}\n")
    print(f"Seeded: project Storefront ({pid}), 4 guarded flags, Production key {prod['api_key']}.")


if __name__ == "__main__":
    main()
