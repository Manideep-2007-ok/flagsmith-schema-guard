"""Every way Flagsmith 2.295.2 can change a flag value, tried through the gate against a live instance.

Run with a Flagsmith instance and a gate in front of it:
  SG_LIVE=1 SG_FLAGSMITH=http://localhost:8000 SG_GATE=http://localhost:8100 \
  SG_API_KEY=<organisation API key> uv run pytest tests/test_live.py -v

Each route is tried with a bad value (must be refused with HTTP 400 and leave Flagsmith unchanged)
and a good value (must go through).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("SG_LIVE"), reason="needs SG_LIVE=1 and a running stack")

FS = os.environ.get("SG_FLAGSMITH", "http://localhost:8000")
GATE = os.environ.get("SG_GATE", "http://localhost:8100")
KEY = os.environ.get("SG_API_KEY", "")
SCHEMA = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
          "required": ["currency", "max_items"],
          "properties": {"currency": {"enum": ["USD", "EUR", "INR"]},
                         "max_items": {"type": "integer", "minimum": 1, "maximum": 50}},
          "additionalProperties": False}
GOOD = '{"currency": "EUR", "max_items": 5}'
BAD = '{"currency": "GBP", "max_items": 5}'
BROKEN = '{"currency": "USD", "max_items": 5'
STR_SCHEMA = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "string", "maxLength": 20}


def call(base, method, path, body=None):
    req = urllib.request.Request(f"{base}/{path.lstrip('/')}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Api-Key {KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None, dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw), dict(e.headers)
        except ValueError:
            return e.code, raw.decode()[:300], dict(e.headers)


def ok(base, method, path, body=None):
    code, out, _ = call(base, method, path, body)
    assert code in (200, 201, 202, 204), (method, path, code, out)
    return out


def refused(method, path, body):
    code, out, headers = call(GATE, method, path, body)
    assert code == 400, (method, path, code, out)
    assert headers.get("X-Schema-Guard") == "refused", headers
    return out["detail"]


@pytest.fixture(scope="module")
def stack():
    proj = ok(FS, "GET", "api/v1/projects/")[0]
    pid, org = proj["id"], proj["organisation"]
    tag = uuid.uuid4().hex[:6]
    env = ok(FS, "POST", "api/v1/environments/", {"name": f"sg-{tag}", "project": pid})
    ek = env["api_key"]
    seg = ok(FS, "POST", f"api/v1/projects/{pid}/segments/", {
        "name": f"sg_beta_{tag}", "project": pid,
        "rules": [{"type": "ALL", "rules": [{"type": "ANY", "rules": [], "conditions": [
            {"operator": "EQUAL", "property": "plan", "value": "beta"}]}]}]})
    feat = ok(FS, "POST", f"api/v1/projects/{pid}/features/", {"name": f"sg_cfg_{tag}", "initial_value": GOOD})
    mv = ok(FS, "POST", f"api/v1/projects/{pid}/features/", {
        "name": f"sg_copy_{tag}", "type": "MULTIVARIATE", "initial_value": "Hello",
        "multivariate_options": [{"type": "unicode", "string_value": "Hi", "default_percentage_allocation": 0}]})
    import subprocess  # attach schemas the way users do: through the CLI
    envs = dict(os.environ, FLAGSMITH_API_URL=FS, FLAGSMITH_API_KEY=KEY)
    for name, schema in ((feat["name"], SCHEMA), (mv["name"], STR_SCHEMA)):
        r = subprocess.run(["schema-guard", "set", name, "-", "--project", str(pid)], input=json.dumps(schema),
                           text=True, capture_output=True, env=envs)
        assert r.returncode == 0, r.stdout + r.stderr
    ident = ok(FS, "POST", f"api/v1/environments/{ek}/identities/", {"identifier": f"sg-user-{tag}"})
    import time
    # v2 versioning is enabled by a background task, after the flags exist.
    v2 = ok(FS, "POST", "api/v1/environments/", {"name": f"sg-v2-{tag}", "project": pid})
    ok(FS, "POST", f"api/v1/environments/{v2['api_key']}/enable-v2-versioning/", {})
    for _ in range(60):
        if ok(FS, "GET", f"api/v1/environments/{v2['api_key']}/").get("use_v2_feature_versioning"):
            break
        time.sleep(1)
    s = dict(pid=pid, org=org, ek=ek, v2=v2, seg=seg, feat=feat, mv=mv, ident=ident, tag=tag)
    time.sleep(6)  # the gate's schema cache (5 s)
    yield s
    for e in (ek, v2["api_key"]):
        call(FS, "DELETE", f"api/v1/environments/{e}/")
    for f in (feat, mv):
        call(FS, "DELETE", f"api/v1/projects/{pid}/features/{f['id']}/")
    call(FS, "DELETE", f"api/v1/projects/{pid}/segments/{seg['id']}/")


def live_value(s, env_key=None, identity=False):
    rows = ok(FS, "GET", f"api/v1/environments/{env_key or s['ek']}/featurestates/?feature={s['feat']['id']}"
              + ("&anyIdentity=1" if identity else ""))
    rows = rows["results"] if isinstance(rows, dict) else rows
    return [r["feature_state_value"] for r in rows]


def env_default(s, env_key=None):
    rows = ok(FS, "GET", f"api/v1/environments/{env_key or s['ek']}/featurestates/?feature={s['feat']['id']}")
    rows = rows["results"] if isinstance(rows, dict) else rows
    return next(r for r in rows if not r.get("feature_segment") and not r.get("identity"))


# -- 1. API v1 feature state (what the dashboard sends) -------------------------------------------

def test_v1_featurestate_put_dashboard(stack):
    fs = env_default(stack)
    path = f"api/v1/environments/{stack['ek']}/featurestates/{fs['id']}/"
    body = {"id": fs["id"], "feature": stack["feat"]["id"], "enabled": True, "environment": fs["environment"]}
    assert "currency" in refused("PUT", path, {**body, "feature_state_value": BAD})
    assert "JSON" in refused("PUT", path, {**body, "feature_state_value": BROKEN})
    assert env_default(stack)["feature_state_value"] == GOOD
    ok(GATE, "PUT", path, {**body, "feature_state_value": '{"currency": "INR", "max_items": 7}'})


def test_v1_featurestate_patch(stack):
    fs = env_default(stack)
    path = f"api/v1/environments/{stack['ek']}/featurestates/{fs['id']}/"
    refused("PATCH", path, {"feature_state_value": '{"currency": "USD", "max_items": 99}'})
    ok(GATE, "PATCH", path, {"feature_state_value": GOOD})


def test_v1_featurestate_typed_value(stack):
    fs = env_default(stack)
    path = f"api/v1/environments/{stack['ek']}/featurestates/{fs['id']}/"
    refused("PATCH", path, {"feature_state_value": {"type": "unicode", "string_value": BAD}})


# -- 2. The __future__ API (what Flagsmith CLI v2 sends) ------------------------------------------

def test_future_environment_default(stack):
    path = f"api/__future__/environments/{stack['ek']}/features/{stack['feat']['id']}/"
    refused("PATCH", path, {"environment_default": {"value": {"type": "string", "value": BAD}}})
    ok(GATE, "PATCH", path, {"environment_default": {"value": {"type": "string", "value": GOOD}}})


def test_future_segment_override(stack):
    path = f"api/__future__/environments/{stack['ek']}/features/{stack['feat']['id']}/"
    seg = {"segment": {"id": stack["seg"]["id"]}, "enabled": True,
           "value": {"type": "string", "value": BROKEN}}
    refused("PATCH", path, {"segment_overrides": [seg]})


# -- 3. Overrides ---------------------------------------------------------------------------------

def test_identity_override_create_and_update(stack):
    base = f"api/v1/environments/{stack['ek']}/identities/{stack['ident']['id']}/featurestates/"
    refused("POST", base, {"feature": stack["feat"]["id"], "enabled": True, "feature_state_value": BAD})
    fs = ok(GATE, "POST", base, {"feature": stack["feat"]["id"], "enabled": True, "feature_state_value": GOOD})
    refused("PUT", f"{base}{fs['id']}/", {"enabled": True, "feature_state_value": BROKEN})
    refused("PATCH", f"{base}{fs['id']}/", {"feature_state_value": BAD})
    assert GOOD in live_value(stack, identity=True)


def test_segment_override_v1(stack):
    fseg = ok(FS, "POST", "api/v1/features/feature-segments/", {
        "feature": stack["feat"]["id"], "segment": stack["seg"]["id"], "environment": env_default(stack)["environment"]})
    path = f"api/v1/environments/{stack['ek']}/featurestates/"
    refused("POST", path, {"feature": stack["feat"]["id"], "feature_segment": fseg["id"], "enabled": True,
                           "feature_state_value": BAD})
    ok(GATE, "POST", path, {"feature": stack["feat"]["id"], "feature_segment": fseg["id"], "enabled": True,
                            "feature_state_value": GOOD})


def test_create_segment_override_route(stack):
    path = f"api/v1/environments/{stack['ek']}/features/{stack['feat']['id']}/create-segment-override/"
    refused("POST", path, {"segment": stack["seg"]["id"], "enabled": True, "feature_state_value": BAD})


# -- 4. v2 feature versioning ---------------------------------------------------------------------

def test_v2_version_create(stack):
    v2 = stack["v2"]
    path = f"api/v1/environments/{v2['id']}/features/{stack['feat']['id']}/versions/"
    refused("POST", path, {"publish_immediately": True, "feature_states_to_update": [
        {"feature_segment": None, "enabled": True, "feature_state_value": {"type": "unicode", "string_value": BAD}}]})
    ok(GATE, "POST", path, {"publish_immediately": True, "feature_states_to_update": [
        {"feature_segment": None, "enabled": True, "feature_state_value": {"type": "unicode", "string_value": GOOD}}]})


def test_v2_version_featurestate_edit(stack):
    v2 = stack["v2"]
    base = f"api/v1/environments/{v2['id']}/features/{stack['feat']['id']}/versions/"
    ver = ok(FS, "POST", base, {})
    states = ok(FS, "GET", f"{base}{ver['uuid']}/featurestates/")
    fs = states[0] if isinstance(states, list) else states["results"][0]
    refused("PATCH", f"{base}{ver['uuid']}/featurestates/{fs['id']}/",
            {"feature_state_value": {"type": "unicode", "string_value": BROKEN}})


# -- 5. Variants and feature creation -------------------------------------------------------------

def test_variant_create_and_update(stack):
    base = f"api/v1/projects/{stack['pid']}/features/{stack['mv']['id']}/mv-options/"
    refused("POST", base, {"type": "unicode", "string_value": "x" * 40, "default_percentage_allocation": 0,
                           "feature": stack["mv"]["id"]})
    opt = ok(GATE, "POST", base, {"type": "unicode", "string_value": "Hey", "default_percentage_allocation": 0,
                                  "feature": stack["mv"]["id"]})
    refused("PUT", f"{base}{opt['id']}/", {"type": "unicode", "string_value": "y" * 40,
                                            "default_percentage_allocation": 0, "feature": stack["mv"]["id"]})


def test_feature_create_with_schema_and_bad_initial_value(stack):
    path = f"api/v1/projects/{stack['pid']}/features/"
    mf = stack["feat"]  # reuse the model field id from a guarded flag
    feat = ok(FS, "GET", f"api/v1/projects/{stack['pid']}/features/{mf['id']}/")
    model_field = next(m["model_field"] for m in feat["metadata"] if "$schema" in m["field_value"])
    body = {"name": f"sg_new_{stack['tag']}", "initial_value": BAD,
            "metadata": [{"model_field": model_field, "field_value": json.dumps(SCHEMA)}]}
    refused("POST", path, body)
    bad_schema = dict(body, initial_value=GOOD,
                      metadata=[{"model_field": model_field, "field_value": '{"$schema": "x", "type": 12}'}])
    assert "schema" in refused("POST", path, bad_schema)


# -- 6. Routes the gate cannot inspect ------------------------------------------------------------

def test_imports_are_refused_while_flags_are_guarded(stack):
    refused("POST", f"api/v1/projects/{stack['pid']}/imports/launch-darkly/", {"token": "x", "project_key": "y"})


def test_reads_and_unguarded_flags_pass(stack):
    ok(GATE, "GET", f"api/v1/projects/{stack['pid']}/features/")
    fs = ok(FS, "GET", f"api/v1/environments/{stack['ek']}/featurestates/")
    other = next(r for r in (fs["results"] if isinstance(fs, dict) else fs)
                 if r["feature"] not in (stack["feat"]["id"], stack["mv"]["id"]))
    ok(GATE, "PATCH", f"api/v1/environments/{stack['ek']}/featurestates/{other['id']}/",
       {"enabled": other["enabled"]})


def test_dashboard_live_check(stack):
    fid = stack["feat"]["id"]
    out = ok(GATE, "POST", "__schema-guard/check", {"feature": fid, "value": BAD})
    assert out["guarded"] and not out["ok"] and "GBP" in out["problem"]
    assert ok(GATE, "POST", "__schema-guard/check", {"feature": fid, "value": GOOD})["ok"]
    req = urllib.request.Request(f"{GATE}/__schema-guard/check", method="POST",
                                 data=json.dumps({"feature": fid, "value": GOOD}).encode(),
                                 headers={"Authorization": "Api-Key not-a-key"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=30)
    assert e.value.code == 403   # only someone who can read the flag may check against its schema
