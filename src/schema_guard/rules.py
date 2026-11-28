"""Work out what a write request to Flagsmith would store: which flag, and which values.

Flagsmith 2.295.2 can set a flag value through many routes (dashboard, CLI, API v1, the `__future__`
API, v2 feature versions, identity overrides, segment overrides, variants, feature creation). Each one
is listed here and covered by tests/test_rules.py and the live matrix in tests/test_live.py.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .flagsmith import SCHEMA_MARKER

WRITE_METHODS = {"POST", "PUT", "PATCH"}

# Routes whose path names the feature.
_FEATURE_IN_PATH = [
    re.compile(r"^/api/v1/projects/\d+/features/(?P<f>\d+)/"),                       # feature, mv-options
    re.compile(r"^/api/v1/environments/[^/]+/features/(?P<f>\d+)/"),                 # v2 versions, create-segment-override
    re.compile(r"^/api/__future__/environments/[^/]+/features/(?P<f>\d+)/"),         # CLI v2 / future API
]
_FEATURE_CREATE = re.compile(r"^/api/v1/projects/(?P<p>\d+)/features/$")
# Detail routes we can read back (GET) to learn the feature of an existing feature state.
_READABLE_DETAIL = [
    re.compile(r"^/api/v1/environments/[^/]+/featurestates/\d+/$"),
    re.compile(r"^/api/v1/environments/[^/]+/identities/[^/]+/featurestates/\d+/$"),
    re.compile(r"^/api/v1/environments/[^/]+/edge-identities/[^/]+/edge-featurestates/[^/]+/$"),
]
# Routes that write values the gate cannot see (file imports) or that bypass the API (Django admin).
_OPAQUE = [
    (re.compile(r"^/api/v1/features/feature-import/"), "feature import"),
    (re.compile(r"^/api/v1/projects/\d+/feature-imports/"), "feature import"),
    (re.compile(r"^/api/v1/projects/\d+/imports/"), "LaunchDarkly import"),
    (re.compile(r"^/admin/"), "Django admin"),
]
_MV_TYPES = {"unicode": "string_value", "int": "integer_value", "bool": "boolean_value"}


@dataclass
class Write:
    method: str
    path: str
    feature_id: int | None = None
    values: list[tuple[str, object]] = field(default_factory=list)  # (where, value)
    new_schema: object | None = None   # a schema sent in this request's metadata
    lookup: str | None = None          # GET this path to learn the feature
    opaque: str | None = None          # a route whose values the gate cannot inspect
    project_id: int | None = None


def _stored(fsv: object) -> object:
    """A feature_state_value may be a raw value or {"type": ..., "string_value": ...}."""
    if isinstance(fsv, dict):
        for k in ("string_value", "integer_value", "boolean_value", "value"):
            if k in fsv and fsv[k] is not None:
                return fsv[k]
        return None
    return fsv


def collect_values(body: object, where: str = "value") -> list[tuple[str, object]]:
    found: list[tuple[str, object]] = []

    def walk(node: object, label: str) -> None:
        if isinstance(node, list):
            for i, child in enumerate(node):
                walk(child, f"{label}[{i}]")
            return
        if not isinstance(node, dict):
            return
        if "feature_state_value" in node:
            v = _stored(node["feature_state_value"])
            if v is not None:
                seg = node.get("feature_segment")
                found.append(("segment override" if seg else
                               "identity override" if node.get("identity") else label, v))
        if "initial_value" in node and node["initial_value"] not in (None, ""):
            found.append(("initial value", node["initial_value"]))
        val = node.get("value")
        if isinstance(val, dict) and "type" in val and "value" in val:     # __future__ API
            found.append((label, val["value"]))
        mv_key = _MV_TYPES.get(node.get("type")) if isinstance(node.get("type"), str) else None
        if mv_key and mv_key in node and "feature_state_value" not in node:
            found.append(("variant " + str(node.get("key") or node.get("id") or ""), node[mv_key]))
        elif "string_value" in node and "default_percentage_allocation" in node:
            found.append(("variant " + str(node.get("key") or node.get("id") or ""), node["string_value"]))
        for k, child in node.items():
            if k in ("feature_state_value", "value", "metadata", "rules", "conditions"):
                continue
            nxt = {"environment_default": "environment default",
                   "segment_overrides": "segment override",
                   "feature_states_to_create": "new override",
                   "feature_states_to_update": "value",
                   "multivariate_options": "variant"}.get(k, label)
            walk(child, nxt)

    walk(body, where)
    return found


def schema_in_metadata(body: object) -> object | None:
    if not isinstance(body, dict):
        return None
    for m in body.get("metadata") or []:
        raw = m.get("field_value") if isinstance(m, dict) else None
        if isinstance(raw, str) and SCHEMA_MARKER in raw:
            try:
                return json.loads(raw)
            except ValueError:
                return raw  # reported as an invalid schema
    return None


def parse(method: str, raw_path: str, raw_body: bytes | None) -> Write | None:
    """None when the request cannot change a flag value."""
    method = method.upper()
    if method not in WRITE_METHODS:
        return None
    path = raw_path.split("?", 1)[0]
    if not path.endswith("/"):
        path += "/"
    for rx, what in _OPAQUE:
        if rx.match(path):
            return Write(method, path, opaque=what)
    if not (path.startswith("/api/v1/") or path.startswith("/api/__future__/")):
        return None
    try:
        body = json.loads(raw_body) if raw_body else None
    except ValueError:
        return None
    w = Write(method, path, values=collect_values(body), new_schema=schema_in_metadata(body))
    if not w.values and w.new_schema is None:
        return None
    for rx in _FEATURE_IN_PATH:
        m = rx.match(path)
        if m:
            w.feature_id = int(m.group("f"))
            break
    if w.feature_id is None and isinstance(body, dict) and isinstance(body.get("feature"), int):
        w.feature_id = body["feature"]
    m = _FEATURE_CREATE.match(path)
    if m:
        w.project_id = int(m.group("p"))
    if w.feature_id is None and any(rx.match(path) for rx in _READABLE_DETAIL):
        w.lookup = path
    return w
