"""Walk through what Schema Guard changes. Run ./demo/up.sh first."""

import json
import os
import sys
import time
import urllib.error
import urllib.request

S = json.load(open(".state.json"))
GUARD = f"http://localhost:{os.environ.get('GUARD_PORT', '8000')}"
DIRECT = f"http://localhost:{os.environ.get('FLAGSMITH_DIRECT_PORT', '8001')}"
SHOP = f"http://localhost:{os.environ.get('SHOP_PORT', '8090')}"
EK = S["environment_key"]
BAD = {"currency": "GBP", "max_items": 10, "free_shipping_over": 50, "payment_methods": ["card", "paypal"]}
GOOD = dict(BAD, currency="EUR")
ORIGINAL = dict(BAD, currency="USD")
PAUSE = float(os.environ.get("TRY_PAUSE", "1.5"))


def http(method, url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Authorization": f"Api-Key {S['master_api_key']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def default_state(base):
    _, body = http("GET", f"{base}/api/v1/environments/{EK}/featurestates/?feature_name=checkout_config")
    return [s for s in json.loads(body)["results"] if not s.get("feature_segment") and not s.get("identity")][0]


def set_value(base, value):
    fs = default_state(base)
    return http("PATCH", f"{base}/api/v1/environments/{EK}/featurestates/{fs['id']}/",
                {"feature_state_value": json.dumps(value)})


def shop(path=""):
    time.sleep(0.5)
    code, body = http("GET", SHOP + path)
    title = body.split("<title>")[1].split("</title>")[0] if "<title>" in body else "?"
    return f"HTTP {code}  {title}"


def step(text):
    print(f"\n\033[1m{text}\033[0m")
    time.sleep(PAUSE)


step("0. The shop is up.")
print("   shop:", shop())

step("1. Without the guard: set checkout_config currency to GBP, straight to Flagsmith (:8001).")
code, _ = set_value(DIRECT, BAD)
print(f"   Flagsmith says HTTP {code}: saved.")
print("   shop:", shop(), " <- every customer, right now")
set_value(DIRECT, ORIGINAL)
print("   (put back)  shop:", shop())

step("2. With the guard: the same change through Schema Guard (:8000), the door the dashboard and CLI use.")
code, body = set_value(GUARD, BAD)
print(f"   HTTP {code}: {json.loads(body)['detail']}")
print("   shop:", shop())

step("3. A valid change still goes straight through.")
code, _ = set_value(GUARD, GOOD)
print(f"   HTTP {code}: saved.  shop:", shop())
set_value(GUARD, ORIGINAL)

step("4. Backstop: a bad value that skipped the gate (Django admin, an import) for user priya.")
_, body = http("GET", f"{DIRECT}/api/v1/environments/{EK}/identities/?q=priya")
ident = json.loads(body)["results"][0]
_, body = http("GET", f"{DIRECT}/api/v1/environments/{EK}/identities/{ident['id']}/featurestates/")
states = json.loads(body)
states = states.get("results", states) if isinstance(states, dict) else states
fs = next(s for s in states if s.get("feature_state_value") and "currency" in str(s["feature_state_value"]))
path = f"{DIRECT}/api/v1/environments/{EK}/identities/{ident['id']}/featurestates/{fs['id']}/"
PRIYA = dict(ORIGINAL, currency="INR", payment_methods=["upi", "card"])
http("PATCH", path, {"feature_state_value": json.dumps(dict(PRIYA, max_items="ten"))})
print("   shop for priya:", shop("?user=priya"))
print("   Schema Guard re-checks every value every 10 s and marks the flag Unhealthy in Flagsmith.")
print(f"   Open {GUARD} -> Storefront -> Production -> checkout_config -> Health.")
if "--keep" not in sys.argv:
    input("   Press Enter to fix it again ... ")
    http("PATCH", path, {"feature_state_value": json.dumps(PRIYA)})
    print("   fixed; the flag turns Healthy on the next scan.  shop for priya:", shop("?user=priya"))
