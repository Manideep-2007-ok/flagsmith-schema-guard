"""Offline tests: request parsing, validation, schema inference and the gate's decisions.

The request bodies below are the shapes Flagsmith 2.295.2's dashboard, API and CLI v2 actually send
(captured while building tests/test_live.py, which replays them against a real instance).
"""

import json

import pytest

from schema_guard.flagsmith import Guarded, schema_from_metadata
from schema_guard.gate import Gate
from schema_guard.infer import DRAFT, infer
from schema_guard.rules import collect_values, parse
from schema_guard.validate import check, check_schema, coerce

SCHEMA = {
    "$schema": DRAFT,
    "type": "object",
    "required": ["currency", "max_items"],
    "additionalProperties": False,
    "properties": {"currency": {"enum": ["USD", "EUR", "INR"]},
                   "max_items": {"type": "integer", "minimum": 1, "maximum": 50}},
}
GOOD = '{"currency": "EUR", "max_items": 3}'
BAD = '{"currency": "GBP", "max_items": 3}'


def b(obj) -> bytes:
    return json.dumps(obj).encode()


# -- rules.parse: every write path -------------------------------------------------------------

def test_reads_are_ignored():
    assert parse("GET", "/api/v1/projects/1/features/8/", None) is None
    assert parse("DELETE", "/api/v1/projects/1/features/8/", None) is None


def test_non_api_paths_are_ignored():
    assert parse("POST", "/static/app.js", b({"feature_state_value": 1})) is None


def test_dashboard_put_featurestate():
    w = parse("PUT", "/api/v1/environments/abc/featurestates/12/",
              b({"feature": 8, "enabled": True, "feature_state_value": BAD}))
    assert w.feature_id == 8 and w.values == [("value", BAD)]


def test_typed_feature_state_value():
    w = parse("PATCH", "/api/v1/environments/abc/featurestates/12/",
              b({"feature_state_value": {"type": "unicode", "string_value": BAD}}))
    assert w.values == [("value", BAD)]
    assert w.feature_id is None and w.lookup == "/api/v1/environments/abc/featurestates/12/"


def test_future_api_used_by_flagsmith_cli():
    w = parse("PATCH", "/api/__future__/environments/abc/features/8/",
              b({"environment_default": {"value": {"type": "string", "value": BAD}},
                 "segment_overrides": [{"segment_id": 3, "value": {"type": "string", "value": GOOD}}]}))
    assert w.feature_id == 8
    assert w.values == [("environment default", BAD), ("segment override[0]", GOOD)]


def test_identity_override_needs_lookup():
    w = parse("PUT", "/api/v1/environments/abc/identities/77/featurestates/9/",
              b({"enabled": True, "feature_state_value": BAD}))
    assert w.lookup and w.feature_id is None


def test_identity_override_create_names_feature():
    w = parse("POST", "/api/v1/environments/abc/identities/77/featurestates/",
              b({"feature": 8, "enabled": True, "feature_state_value": BAD, "identity": 77}))
    assert w.feature_id == 8 and w.values == [("identity override", BAD)]


def test_segment_override_v1():
    w = parse("POST", "/api/v1/features/featurestates/",
              b({"feature": 8, "environment": 1, "feature_segment": 4, "feature_state_value": BAD}))
    assert w.values == [("segment override", BAD)]


def test_v2_version_create():
    w = parse("POST", "/api/v1/environments/abc/features/8/versions/",
              b({"publish_immediately": True,
                 "feature_states_to_update": [{"feature_segment": None, "enabled": True,
                                               "feature_state_value": {"type": "unicode", "string_value": BAD}}]}))
    assert w.feature_id == 8 and w.values == [("value[0]", BAD)]


def test_multivariate_option():
    w = parse("POST", "/api/v1/projects/1/features/8/mv-options/",
              b({"type": "unicode", "string_value": BAD, "default_percentage_allocation": 50, "feature": 8}))
    assert w.feature_id == 8 and w.values[0][1] == BAD


def test_feature_create_with_initial_value_and_schema():
    meta = [{"model_field": 1, "field_value": json.dumps(SCHEMA)}]
    w = parse("POST", "/api/v1/projects/1/features/", b({"name": "x", "initial_value": BAD, "metadata": meta}))
    assert w.project_id == 1 and w.new_schema == SCHEMA and w.values == [("initial value", BAD)]


def test_metadata_text_is_not_a_value():
    assert collect_values({"metadata": [{"field_value": "feature_state_value"}]}) == []


def test_imports_and_admin_are_opaque():
    assert parse("POST", "/api/v1/features/feature-import/1/", b"x").opaque == "feature import"
    assert parse("POST", "/api/v1/projects/1/imports/launch-darkly/", b"{}").opaque == "LaunchDarkly import"
    assert parse("POST", "/admin/features/featurestate/1/change/", b"a=b").opaque == "Django admin"


def test_query_string_and_missing_slash():
    w = parse("PATCH", "/api/v1/environments/abc/featurestates/12?x=1", b({"feature_state_value": 1}))
    assert w.path.endswith("/12/")


def test_garbage_body_is_not_a_write():
    assert parse("POST", "/api/v1/features/featurestates/", b"not json") is None


# -- validate -----------------------------------------------------------------------------------

def test_check_ok_and_bad():
    assert check(GOOD, SCHEMA) is None
    assert "currency" in check(BAD, SCHEMA) and "GBP" in check(BAD, SCHEMA)


def test_check_broken_json():
    assert check('{"currency": "USD",', SCHEMA).startswith("is not valid JSON")


def test_check_counts_extra_errors():
    msg = check('{"currency": "GBP", "max_items": 99, "x": 1}', SCHEMA)
    assert "(+2 more)" in msg


def test_coerce_scalars():
    assert coerce("42", {"type": "integer"}) == (42, None)
    assert coerce("true", {"type": "boolean"}) == (True, None)
    assert coerce(" 1.5", {"type": "number"}) == (1.5, None)
    assert coerce("abc", {"type": "integer"})[1].startswith("must be a number")


def test_check_formats_and_patterns():
    s = {"type": "string", "pattern": "^v[0-9]+$"}
    assert check("v12", s) is None and check("12", s)
    assert check("not a mail", {"type": "string", "format": "email"})


def test_check_schema():
    assert check_schema(SCHEMA) is None
    assert check_schema({"type": "nope"}).startswith("not a valid JSON Schema")
    assert check_schema([1]) == "a schema must be a JSON object"


# -- infer --------------------------------------------------------------------------------------

def test_infer_merges_values():
    s = infer(['{"a": 1, "b": "x"}', '{"a": 2.5}'])
    assert s["$schema"] == DRAFT and s["type"] == "object"
    assert s["properties"]["a"] == {"type": "number"} and s["required"] == ["a"]
    for v in ('{"a": 1, "b": "x"}', '{"a": 2.5}'):
        assert check(v, s) is None


def test_infer_scalars_and_arrays():
    assert infer([1, 2])["type"] == "integer"
    assert infer(["[1, 2]", "[3]"])["items"] == {"type": "integer"}
    assert sorted(infer([1, "x"])["type"]) == ["integer", "string"]


def test_schema_from_metadata():
    meta = [{"id": 5, "field_value": "owner: payments"}, {"id": 6, "field_value": json.dumps(SCHEMA)}]
    assert schema_from_metadata(meta) == (6, SCHEMA)
    assert schema_from_metadata([{"id": 1, "field_value": '{"$schema" broken'}]) == (None, None)


# -- gate ---------------------------------------------------------------------------------------

class FakeRegistry:
    def __init__(self, guarded):
        self.g = {x.feature_id: x for x in guarded}

    def get(self, fid):
        return self.g.get(int(fid))

    def all(self):
        return list(self.g.values())


class FakeClient:
    def __init__(self, routes=None):
        self.routes = routes or {}

    def get(self, path):
        return self.routes[path]


@pytest.fixture
def gate():
    reg = FakeRegistry([Guarded(8, "checkout_config", 1, SCHEMA, 6)])
    return Gate(FakeClient({"/api/v1/environments/abc/featurestates/12/": {"feature": 8},
                            "/api/v1/environments/abc/featurestates/13/": {"feature": 99}}), reg)


def test_gate_refuses_bad_value(gate):
    v = gate.decide(parse("PUT", "/api/v1/environments/abc/featurestates/1/", b({"feature": 8, "feature_state_value": BAD})))
    assert not v.allowed and v.flag == "checkout_config" and "GBP" in v.message


def test_gate_allows_good_value(gate):
    assert gate.decide(parse("PUT", "/api/v1/environments/abc/featurestates/1/",
                             b({"feature": 8, "feature_state_value": GOOD}))).allowed


def test_gate_looks_up_feature(gate):
    bad = parse("PATCH", "/api/v1/environments/abc/featurestates/12/", b({"feature_state_value": BAD}))
    assert not gate.decide(bad).allowed
    other = parse("PATCH", "/api/v1/environments/abc/featurestates/13/", b({"feature_state_value": BAD}))
    assert gate.decide(other).allowed


def test_gate_ignores_unguarded_flags(gate):
    assert gate.decide(parse("PUT", "/api/v1/environments/abc/featurestates/1/",
                             b({"feature": 3, "feature_state_value": "anything"}))).allowed


def test_gate_fails_closed_when_flag_unknown(gate):
    w = parse("POST", "/api/v1/features/featurestates/", b({"feature_state_value": BAD}))
    assert not gate.decide(w).allowed


def test_gate_refuses_imports_only_when_something_is_guarded(gate):
    w = parse("POST", "/api/v1/features/feature-import/1/", b"x")
    assert not gate.decide(w).allowed
    assert Gate(FakeClient(), FakeRegistry([])).decide(w).allowed
    assert Gate(FakeClient(), FakeRegistry([Guarded(8, "c", 1, SCHEMA, 6)]), allow_opaque=True).decide(w).allowed


def test_gate_checks_new_schema_and_initial_value(gate):
    meta = [{"model_field": 1, "field_value": json.dumps(SCHEMA)}]
    assert not gate.decide(parse("POST", "/api/v1/projects/1/features/",
                                 b({"name": "n", "initial_value": BAD, "metadata": meta}))).allowed
    assert gate.decide(parse("POST", "/api/v1/projects/1/features/",
                             b({"name": "n", "initial_value": GOOD, "metadata": meta}))).allowed
    broken = [{"model_field": 1, "field_value": json.dumps({"$schema": DRAFT, "type": "nope"})}]
    assert not gate.decide(parse("POST", "/api/v1/projects/1/features/", b({"name": "n", "metadata": broken}))).allowed


# -- YAML and TOML values -----------------------------------------------------------------------

YAML_SCHEMA = dict(SCHEMA, **{"x-format": "yaml"})
TOML_SCHEMA = dict(SCHEMA, **{"x-format": "toml"})


def test_yaml_values():
    assert check("currency: EUR\nmax_items: 3\n", YAML_SCHEMA) is None
    assert "GBP" in check("currency: GBP\nmax_items: 3\n", YAML_SCHEMA)
    assert check("currency: [EUR\n", YAML_SCHEMA).startswith("is not valid YAML")


def test_toml_values():
    assert check('currency = "INR"\nmax_items = 7\n', TOML_SCHEMA) is None
    assert "maximum" in check('currency = "INR"\nmax_items = 70\n', TOML_SCHEMA)
    assert check("currency = \n", TOML_SCHEMA).startswith("is not valid TOML")


def test_unknown_format_is_a_bad_schema():
    assert "x-format" in check_schema(dict(SCHEMA, **{"x-format": "xml"}))


def test_infer_yaml():
    s = infer(["currency: USD\nmax_items: 10\n", "currency: EUR\nmax_items: 3\n"], "yaml")
    assert s["x-format"] == "yaml" and s["properties"]["max_items"] == {"type": "integer"}
    assert check("currency: INR\nmax_items: 1\n", s) is None


def test_gate_checks_yaml(gate):
    gate.registry.g[8].schema = YAML_SCHEMA
    bad = parse("PUT", "/api/v1/environments/abc/featurestates/1/",
                b({"feature": 8, "feature_state_value": "currency: GBP\nmax_items: 3\n"}))
    assert not gate.decide(bad).allowed


def test_registry_reloads_in_the_background():
    import time
    from schema_guard.flagsmith import Registry

    class Client:
        calls = 0

        def projects(self):
            Client.calls += 1
            return [{"id": 1}]

        def features(self, pid):
            return [{"id": 8, "name": "c", "metadata": [{"id": 1, "field_value": json.dumps(SCHEMA)}]}]

    reg = Registry(Client(), ttl=0.2, background=True)
    assert reg.get(8).name == "c"            # first load is synchronous
    time.sleep(0.5)
    assert Client.calls >= 3                 # the thread kept reloading with no writes coming in
    t = time.monotonic()
    assert reg.get(8).name == "c"
    assert time.monotonic() - t < 0.05       # and the write did not wait for a reload


def test_registry_never_checks_against_a_copy_older_than_ttl():
    # CI caught this: an idle gate, a schema attached straight in Flagsmith, then a bad write.
    import time
    from schema_guard.flagsmith import Registry

    class Client:
        schema_attached = False

        def projects(self):
            return [{"id": 1}]

        def features(self, pid):
            if Client.schema_attached:
                time.sleep(0.3)              # listing every flag takes a while on a real instance
            meta = [{"id": 1, "field_value": json.dumps(SCHEMA)}] if Client.schema_attached else []
            return [{"id": 8, "name": "c", "metadata": meta}]

    reg = Registry(Client(), ttl=0.05, background=True)
    reg._thread = object()                   # the refresher has stalled: only the age check is left
    assert reg.get(8) is None
    Client.schema_attached = True
    time.sleep(0.1)
    assert reg.get(8) is not None
