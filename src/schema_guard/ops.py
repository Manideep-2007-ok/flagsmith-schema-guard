"""Operations on a Flagsmith instance: find flags, list every stored value, attach schemas."""

from __future__ import annotations

import json
from dataclasses import dataclass

from .flagsmith import SCHEMA_FIELD, SCHEMA_MARKER, Client, FlagsmithError, schema_from_metadata
from .infer import DRAFT
from .validate import check, check_schema


@dataclass
class Stored:
    environment: str
    where: str
    value: object


def find_feature(client: Client, name: str, project: str | None = None) -> dict:
    hits = []
    for p in client.projects():
        if project and str(p["id"]) != str(project) and p["name"] != project:
            continue
        hits += [dict(f, _project=p) for f in client.features(p["id"]) if f["name"] == name]
    if not hits:
        raise FlagsmithError(f"no flag named {name!r}" + (f" in project {project!r}" if project else ""))
    if len(hits) > 1:
        raise FlagsmithError(f"{len(hits)} projects have a flag named {name!r}; pass --project")
    return hits[0]


def stored_values(client: Client, feature: dict) -> list[Stored]:
    """Every value the flag can serve: environment defaults, segment and identity overrides, variants."""
    out: list[Stored] = []
    pid = feature["_project"]["id"]
    for env in client.environments(pid):
        base = f"api/v1/environments/{env['api_key']}/featurestates/?feature={feature['id']}"
        # Flagsmith lists identity overrides only with anyIdentity (features/views.py, 2.295.2).
        for fs in list(client.pages(base)) + list(client.pages(base + "&anyIdentity=1")):
            v = fs.get("feature_state_value")
            if v is None:
                continue
            ident = fs.get("identity")
            where = (f"identity {ident.get('identifier', ident.get('id'))}" if isinstance(ident, dict) else
                     "identity override" if ident else
                     "segment override" if fs.get("feature_segment") else "environment default")
            out.append(Stored(env["name"], where, v))
    for mv in feature.get("multivariate_options") or []:
        v = mv.get("string_value") if mv.get("type") == "unicode" else mv.get("integer_value") \
            if mv.get("type") == "int" else mv.get("boolean_value")
        if v is not None:
            out.append(Stored("all", f"variant {mv.get('key') or mv.get('id')}", v))
    return out


def _model_field_id(client: Client, org_id: int) -> int:
    """The metadata model field that holds schemas on features (created on first use)."""
    for p in client.projects():
        for f in client.features(p["id"]):
            for m in f.get("metadata") or []:
                if SCHEMA_MARKER in str(m.get("field_value")):
                    return int(m["model_field"])
    types = client.get(f"api/v1/organisations/{org_id}/metadata-model-fields/supported-content-types/")
    ct = next(t["id"] for t in types if t["model"] == "feature")
    code, field = client.request("POST", "api/v1/metadata/fields/", {
        "name": SCHEMA_FIELD, "type": "multiline_str", "organisation": org_id,
        "description": "JSON Schema that this flag's values must match (enforced by Schema Guard)."})
    if code in (200, 201):
        code, mf = client.request("POST", f"api/v1/organisations/{org_id}/metadata-model-fields/",
                                  {"field": field["id"], "content_type": ct, "is_required_for": []})
        if code in (200, 201):
            return int(mf["id"])
    existing = [m for m in client.pages(f"api/v1/organisations/{org_id}/metadata-model-fields/?content_type={ct}")]
    if len(existing) == 1:
        return int(existing[0]["id"])
    raise FlagsmithError("could not find or create the value_schema metadata field "
                         f"(HTTP {code}: {str(field)[:160]})")


@dataclass
class Result:
    project_id: int
    flag: str
    environment: str
    where: str
    problem: str | None


def scan(client: Client, project: str | None = None) -> list[Result]:
    """Check every value that every guarded flag serves today."""
    from .flagsmith import Registry

    reg = Registry(client, ttl=0)
    reg.refresh()
    if project:   # accept a project name as well as its id
        ids = [str(p["id"]) for p in client.projects() if str(p["id"]) == str(project) or p["name"] == project]
        if not ids:
            raise FlagsmithError(f"no project {project!r}")
        project = ids[0]
    envs: dict[int, list[str]] = {}
    out: list[Result] = []
    for g in sorted(reg.all(), key=lambda g: (g.project_id, g.name)):
        if project and str(g.project_id) != str(project):
            continue
        f = find_feature(client, g.name, str(g.project_id))
        if g.project_id not in envs:
            envs[g.project_id] = [e["name"] for e in client.environments(g.project_id)]
        for s in stored_values(client, f):
            p = check(s.value, g.schema)
            # A variant is shared by every environment of the project.
            for env in envs[g.project_id] if s.environment == "all" else [s.environment]:
                out.append(Result(g.project_id, g.name, env, s.where, p))
    return out


def violations(schema: dict, values: list[Stored]) -> list[tuple[Stored, str]]:
    return [(s, p) for s in values if (p := check(s.value, schema))]


def set_schema(client: Client, feature: dict, schema: dict, force: bool = False) -> list[tuple[Stored, str]]:
    """Attach `schema` to the flag. Refuses (returns the problems) if live values already break it."""
    schema = {"$schema": DRAFT, **{k: v for k, v in schema.items() if k != "$schema"}} \
        if SCHEMA_MARKER not in schema else schema
    problem = check_schema(schema)
    if problem:
        raise FlagsmithError(f"schema is {problem}")
    bad = violations(schema, stored_values(client, feature))
    if bad and not force:
        return bad
    org = feature["_project"]["organisation"]
    mf = _model_field_id(client, org)
    keep = [{"model_field": m["model_field"], "field_value": m["field_value"]}
            for m in feature.get("metadata") or [] if int(m["model_field"]) != mf]
    pid = feature["_project"]["id"]
    code, body = client.request("PATCH", f"api/v1/projects/{pid}/features/{feature['id']}/",
                                {"metadata": keep + [{"model_field": mf,
                                                      "field_value": json.dumps(schema, indent=2)}]})
    if code != 200:
        raise FlagsmithError(f"saving the schema failed (HTTP {code}): {str(body)[:200]}")
    return bad


def remove_schema(client: Client, feature: dict) -> bool:
    mid, _ = schema_from_metadata(feature.get("metadata"))
    if mid is None:
        return False
    keep = [{"model_field": m["model_field"], "field_value": m["field_value"]}
            for m in feature.get("metadata") or [] if m.get("id") != mid]
    pid = feature["_project"]["id"]
    code, body = client.request("PATCH", f"api/v1/projects/{pid}/features/{feature['id']}/", {"metadata": keep})
    if code != 200:
        raise FlagsmithError(f"removing the schema failed (HTTP {code}): {str(body)[:200]}")
    return True
