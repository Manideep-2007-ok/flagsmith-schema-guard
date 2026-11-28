"""Mirror scan results into Flagsmith's own Feature Health, so a flag serving a value that breaks its
schema shows as Unhealthy in the dashboard (Flagsmith 2.295.2, free and self-hosted).

Values can still reach Flagsmith without passing the gate: Django admin, file imports, or a schema
saved with --force. The periodic scan catches those and Flagsmith shows them where people already look.
"""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlsplit

from .flagsmith import Client, FlagsmithError
from .ops import Result

PROVIDER = "Webhook"
MAX_LINES = 8


class HealthReporter:
    def __init__(self, client: Client, link: str | None = None):
        self.client = client
        self.link = link
        self._urls: dict[int, str] = {}
        self._state: dict[tuple[int, str, str], str] = {}   # (project, flag, env) -> last status sent
        self._loaded: set[int] = set()

    def _webhook(self, project_id: int) -> str:
        if project_id not in self._urls:
            path = f"api/v1/projects/{project_id}/feature-health/providers/"
            have = [p for p in self.client.pages(path) if p.get("name") == PROVIDER]
            if have:
                url = have[0]["webhook_url"]
            else:
                code, body = self.client.request("POST", path, {"name": PROVIDER})
                if code not in (200, 201):
                    raise FlagsmithError(f"could not create a Feature Health provider (HTTP {code}): {str(body)[:160]}")
                url = body["webhook_url"]
            # Flagsmith builds the URL from FLAGSMITH_DOMAIN; reach it the way this client does.
            parts = urlsplit(url)
            self._urls[project_id] = self.client.base + parts.path
        return self._urls[project_id]

    def _load(self, project_id: int) -> None:
        """Learn which flags Flagsmith already shows as unhealthy, so a fixed flag gets cleared."""
        if project_id in self._loaded:
            return
        self._loaded.add(project_id)
        try:
            feats = {f["id"]: f["name"] for f in self.client.features(project_id)}
            envs = {e["id"]: e["name"] for e in self.client.environments(project_id)}
            for ev in self.client.pages(f"api/v1/projects/{project_id}/feature-health/events/"):
                if ev.get("provider_name") == PROVIDER and ev.get("feature") in feats and ev.get("environment") in envs:
                    key = (project_id, feats[ev["feature"]], envs[ev["environment"]])
                    status = ev.get("type", "").lower()
                    blocks = (ev.get("reason") or {}).get("text_blocks") or [{}]
                    self._state[key] = status + "\n" + blocks[0].get("text", "") if status == "unhealthy" else status
        except FlagsmithError:
            pass

    def report(self, results: list[Result]) -> list[tuple[str, str, str]]:
        """Send only changes. Returns the (flag, environment, status) events sent."""
        groups: dict[tuple[int, str, str], list[Result]] = defaultdict(list)
        for r in results:
            groups[(r.project_id, r.flag, r.environment)].append(r)
        sent = []
        for key, rows in sorted(groups.items()):
            pid, flag, env = key
            self._load(pid)
            bad = [r for r in rows if r.problem]
            status = "unhealthy" if bad else "healthy"
            lines = [f"{r.where}: {r.problem}" for r in bad[:MAX_LINES]]
            if len(bad) > MAX_LINES:
                lines.append(f"... and {len(bad) - MAX_LINES} more")
            signature = status + "\n" + "\n".join(lines) if bad else status
            if self._state.get(key, "healthy") == signature:
                continue   # nothing new to tell Flagsmith
            body: dict = {"feature": flag, "environment": env, "status": status}
            if bad:
                body["reason"] = {"text_blocks": [{"title": f"Schema Guard: {len(bad)} value(s) break the schema",
                                                   "text": "\n".join(lines)}],
                                  # Flagsmith 2.295.2 answers 400 when url_blocks is missing, even if empty.
                                  "url_blocks": [{"title": "Schema Guard", "url": self.link}] if self.link else []}
            code, resp = self.client.request("POST", self._webhook(pid), body)
            if code != 200:
                raise FlagsmithError(f"Feature Health event for {flag} failed (HTTP {code}): {str(resp)[:160]}")
            self._state[key] = signature
            sent.append((flag, env, status))
        return sent
