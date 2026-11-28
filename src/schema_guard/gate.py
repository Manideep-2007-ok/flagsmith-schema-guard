"""The gate: decide whether a write to Flagsmith may go through."""

from __future__ import annotations

from dataclasses import dataclass

from .flagsmith import Client, FlagsmithError, Registry
from .rules import Write
from .validate import check, check_schema


@dataclass
class Verdict:
    allowed: bool
    message: str = ""
    flag: str | None = None
    where: str | None = None
    value: object = None


ALLOW = Verdict(True)


class Gate:
    def __init__(self, client: Client, registry: Registry, allow_opaque: bool = False):
        self.client = client
        self.registry = registry
        self.allow_opaque = allow_opaque

    def _feature_of(self, w: Write) -> int | None:
        if w.feature_id is not None:
            return w.feature_id
        if w.lookup:
            try:
                fs = self.client.get(w.lookup)
            except FlagsmithError:
                return None
            f = fs.get("feature") if isinstance(fs, dict) else None
            if isinstance(f, dict):
                f = f.get("id")
            return int(f) if f is not None else None
        return None

    def decide(self, w: Write) -> Verdict:
        if w.opaque:
            if self.allow_opaque or not self.registry.all():
                return ALLOW
            return Verdict(False, f"{w.opaque} writes flag values Schema Guard cannot check. Use the dashboard, "
                                  "the API or the Flagsmith CLI, or start the gate with SCHEMA_GUARD_ALLOW_IMPORTS=1 "
                                  "and run `schema-guard scan` afterwards.")
        schema, name = None, None
        if w.new_schema is not None:
            problem = check_schema(w.new_schema)
            if problem:
                return Verdict(False, f"value_schema is {problem}.")
            schema = w.new_schema
        fid = self._feature_of(w)
        if fid is not None:
            g = self.registry.get(fid)
            if g:
                name = g.name
                schema = schema if schema is not None else g.schema
        elif w.values and w.project_id is None and self.registry.all():
            return Verdict(False, "Schema Guard could not tell which flag this request changes, so it was "
                                  "refused to be safe. Use the dashboard, the API or the Flagsmith CLI.")
        if schema is None:
            return ALLOW
        for where, value in w.values:
            problem = check(value, schema)
            if problem:
                label = f'"{name}"' if name else "this flag"
                return Verdict(False, f"{label} {where}: {problem}", name, where, value)
        return ALLOW
