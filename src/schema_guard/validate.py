"""Check one flag value against its JSON Schema, with messages a person can act on."""

from __future__ import annotations

import json
import tomllib

import jsonschema
import yaml
from jsonschema import Draft202012Validator, FormatChecker

_STRUCTURED = {"object", "array"}
# Flagsmith's editor offers .json, .yaml and .toml for string values. A schema says which one its
# values are written in with "x-format" (default json); the schema then describes the parsed document.
FORMAT_KEY = "x-format"
FORMATS = ("json", "yaml", "toml")


def parse_text(text: str, fmt: str) -> tuple[object, str | None]:
    """Parse a stored string in the given format. Returns (document, error)."""
    if fmt == "yaml":
        try:
            return yaml.safe_load(text), None
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            where = f", line {mark.line + 1} column {mark.column + 1}" if mark else ""
            return None, f"is not valid YAML ({getattr(e, 'problem', None) or e}{where})"
    if fmt == "toml":
        try:
            return tomllib.loads(text), None
        except tomllib.TOMLDecodeError as e:
            return None, f"is not valid TOML ({e})"
    try:
        return json.loads(text), None
    except ValueError as e:
        return None, f"is not valid JSON ({e.msg}, line {e.lineno} column {e.colno})"


def _types(schema: dict) -> set[str]:
    t = schema.get("type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return set(t)
    return set()


def coerce(value: object, schema: dict) -> tuple[object, str | None]:
    """Turn a stored Flagsmith value (string, int or bool) into what the schema describes.

    Flagsmith stores remote config as a string, integer or boolean. A schema for an object or array
    means the string must be JSON; "integer"/"number"/"boolean" accept the matching string forms too.
    Returns (value, error).
    """
    types = _types(schema)
    fmt = schema.get(FORMAT_KEY, "json")
    if isinstance(value, str):
        stripped = value.strip()
        if fmt in ("yaml", "toml"):
            return parse_text(value, fmt)
        if types & _STRUCTURED or (not types and stripped[:1] in ("{", "[")):
            return parse_text(value, "json")
        if types and types <= {"integer", "number"}:
            try:
                return (int(stripped) if "integer" in types and stripped.lstrip("-").isdigit()
                        else float(stripped)), None
            except ValueError:
                return None, f"must be a number, got {value!r}"
        if types == {"boolean"} and stripped.lower() in ("true", "false"):
            return stripped.lower() == "true", None
    return value, None


def check(value: object, schema: dict) -> str | None:
    """None when the value is fine, otherwise one short sentence saying what is wrong."""
    doc, err = coerce(value, schema)
    if err:
        return err
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(doc), key=lambda e: (len(list(e.absolute_path)), e.path))
    if not errors:
        return None
    e = jsonschema.exceptions.best_match(errors) or errors[0]
    where = ".".join(str(p) for p in e.absolute_path)
    msg = e.message
    if len(msg) > 160:
        msg = msg[:157] + "..."
    more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"{where}: {msg}{more}" if where else f"{msg}{more}"


def check_schema(schema: object) -> str | None:
    """None when this is a usable JSON Schema."""
    if not isinstance(schema, dict):
        return "a schema must be a JSON object"
    try:
        Draft202012Validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as e:
        return f"not a valid JSON Schema: {e.message}"
    if schema.get(FORMAT_KEY, "json") not in FORMATS:
        return f'not a valid JSON Schema: "{FORMAT_KEY}" must be one of {", ".join(FORMATS)}'
    return None
