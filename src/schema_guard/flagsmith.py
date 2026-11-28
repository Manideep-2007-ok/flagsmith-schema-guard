"""A small Flagsmith admin-API client and the schema registry (standard library only)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

SCHEMA_FIELD = "value_schema"
SCHEMA_MARKER = "$schema"


class FlagsmithError(Exception):
    pass


class Client:
    """Talks to Flagsmith's admin API with an organisation API key."""

    def __init__(self, base_url: str, api_key: str | None, timeout: float = 15, scheme: str = "Api-Key"):
        self.base = base_url.rstrip("/")
        if self.base.endswith("/api/v1"):
            self.base = self.base[: -len("/api/v1")]
        self.key = api_key
        self.scheme = scheme   # "Token" for a dashboard login token
        self.timeout = timeout

    def request(self, method: str, path: str, body: object | None = None) -> tuple[int, object]:
        url = path if path.startswith("http") else f"{self.base}/{path.lstrip('/')}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"{self.scheme} {self.key}"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw, code = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, code = e.read(), e.code
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise FlagsmithError(f"cannot reach Flagsmith at {self.base}: {getattr(e, 'reason', e)}") from e
        try:
            return code, (json.loads(raw) if raw else None)
        except ValueError:
            return code, raw.decode(errors="replace")[:300]

    def get(self, path: str):
        code, body = self.request("GET", path)
        if code != 200:
            raise FlagsmithError(f"GET {path} -> HTTP {code}: {str(body)[:200]}")
        return body

    def pages(self, path: str):
        """Yield every item of a list endpoint, paginated or not."""
        while path:
            body = self.get(path)
            if isinstance(body, list):
                yield from body
                return
            yield from body.get("results", [])
            path = body.get("next")

    # -- convenience --------------------------------------------------------

    def projects(self) -> list[dict]:
        return list(self.pages("api/v1/projects/"))

    def features(self, project_id: int) -> list[dict]:
        return list(self.pages(f"api/v1/projects/{project_id}/features/?page_size=999"))

    def environments(self, project_id: int) -> list[dict]:
        return list(self.pages(f"api/v1/environments/?project={project_id}"))


def schema_from_metadata(metadata: list[dict] | None) -> tuple[int | None, dict | None]:
    """Find the JSON Schema among a feature's metadata values.

    Flagsmith 2.295.2 returns HTTP 500 when an API key reads metadata field names, so the schema is
    recognised by content instead: a JSON object with a "$schema" key. `schema-guard set` always writes one.
    """
    for m in metadata or []:
        raw = m.get("field_value")
        if not isinstance(raw, str) or SCHEMA_MARKER not in raw:
            continue
        try:
            doc = json.loads(raw)
        except ValueError:
            continue
        if isinstance(doc, dict) and SCHEMA_MARKER in doc:
            return m.get("id"), doc
    return None, None


@dataclass
class Guarded:
    feature_id: int
    name: str
    project_id: int
    schema: dict
    metadata_id: int | None


class Registry:
    """feature id -> schema, never older than `ttl` seconds when a write is checked.

    With background=True (the gate) a daemon thread reloads every ttl/2 seconds, so a write almost
    never waits for Flagsmith to list every flag (about 1 s at 1,000 flags). If that thread falls
    behind and the copy is older than `ttl`, the write reloads it first, as without the thread.
    `invalidate()` reloads at once, so a schema saved through the gate applies to the very next write.
    """

    def __init__(self, client: Client, ttl: float = 5, background: bool = False):
        self.client = client
        self.ttl = ttl
        self.background = background
        self._lock = threading.Lock()
        self._by_id: dict[int, Guarded] = {}
        self._at = 0.0
        self._thread: threading.Thread | None = None

    def refresh(self) -> None:
        by_id: dict[int, Guarded] = {}
        for p in self.client.projects():
            for f in self.client.features(p["id"]):
                mid, schema = schema_from_metadata(f.get("metadata"))
                if schema is not None:
                    by_id[f["id"]] = Guarded(f["id"], f["name"], p["id"], schema, mid)
        with self._lock:
            self._by_id, self._at = by_id, time.monotonic()

    def invalidate(self) -> None:
        self.refresh()

    def _keep_fresh(self) -> None:
        while True:
            time.sleep(max(self.ttl / 2, 0.01))
            try:
                self.refresh()
            except Exception:
                pass   # a write that finds the copy too old reloads it itself and fails closed

    def _fresh(self) -> None:
        if time.monotonic() - self._at > self.ttl:
            self.refresh()
        if self.background and self._thread is None:
            with self._lock:
                if self._thread is None:
                    self._thread = threading.Thread(target=self._keep_fresh, name="schema-guard-registry",
                                                    daemon=True)
                    self._thread.start()

    def get(self, feature_id: int) -> Guarded | None:
        self._fresh()
        return self._by_id.get(int(feature_id))

    def all(self) -> list[Guarded]:
        self._fresh()
        return list(self._by_id.values())
