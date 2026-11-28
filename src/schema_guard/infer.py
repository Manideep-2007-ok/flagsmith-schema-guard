"""Draft a JSON Schema from the values a flag already has, so nobody starts from a blank page."""

from __future__ import annotations

import json

DRAFT = "https://json-schema.org/draft/2020-12/schema"


def _of(v: object) -> dict:
    if isinstance(v, bool):
        return {"type": "boolean"}
    if isinstance(v, int):
        return {"type": "integer"}
    if isinstance(v, float):
        return {"type": "number"}
    if isinstance(v, str):
        return {"type": "string"}
    if v is None:
        return {"type": "null"}
    if isinstance(v, list):
        items: dict | None = None
        for x in v:
            items = _of(x) if items is None else merge(items, _of(x))
        return {"type": "array", "items": items or {}}
    if isinstance(v, dict):
        return {"type": "object", "properties": {k: _of(x) for k, x in v.items()}, "required": sorted(v)}
    return {}


def merge(a: dict, b: dict) -> dict:
    if a == b:
        return a
    if a.get("type") == b.get("type") == "object":
        pa, pb = a["properties"], b["properties"]
        props = {k: merge(pa[k], pb[k]) if k in pa and k in pb else pa.get(k) or pb[k]
                 for k in sorted(set(pa) | set(pb))}
        return {"type": "object", "properties": props,
                "required": sorted(set(a.get("required", [])) & set(b.get("required", [])))}
    if a.get("type") == b.get("type") == "array":
        return {"type": "array", "items": merge(a.get("items", {}), b.get("items", {}))}
    if {a.get("type"), b.get("type")} == {"integer", "number"}:
        return {"type": "number"}
    ta = a.get("type") if isinstance(a.get("type"), list) else [a.get("type")]
    tb = b.get("type") if isinstance(b.get("type"), list) else [b.get("type")]
    if all(t not in ("object", "array") for t in ta + tb):
        return {"type": sorted({t for t in ta + tb if t})}
    return {"anyOf": [a, b]}


def parse_stored(value: object, fmt: str = "json") -> object:
    """Remote config stored as a string that holds JSON (or YAML/TOML) is described as that document."""
    if isinstance(value, str) and fmt in ("yaml", "toml"):
        from .validate import parse_text
        doc, err = parse_text(value, fmt)
        return value if err else doc
    if isinstance(value, str) and value.strip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def infer(values: list[object], fmt: str = "json") -> dict:
    schema: dict | None = None
    for v in values:
        s = _of(parse_stored(v, fmt))
        schema = s if schema is None else merge(schema, s)
    head = {"$schema": DRAFT} | ({"x-format": fmt} if fmt != "json" else {})
    return head | (schema or {})
