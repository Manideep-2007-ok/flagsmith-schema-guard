"""Reverse proxy in front of Flagsmith's API and dashboard that applies the gate to every write."""

from __future__ import annotations

import http.client
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlsplit

from .gate import Gate
from .rules import parse
from .validate import check

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
       "transfer-encoding", "upgrade", "host", "content-length", "accept-encoding"}
NOTICE_PATH = "/__schema-guard/notice.js"
NOTICE_TAG = f'<script src="{NOTICE_PATH}"></script>'.encode()


def log(event: str, **kw) -> None:
    print(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **kw}, default=str), flush=True)


def make_handler(gate: Gate, upstream: str, on_refuse=None):
    up = urlsplit(upstream)
    conn_cls = http.client.HTTPSConnection if up.scheme == "https" else http.client.HTTPConnection
    notice = files("schema_guard").joinpath("notice.js").read_bytes()
    allowed: dict[tuple[str, int], float] = {}   # (credential, feature) -> when Flagsmith said it may read it

    def may_read(auth: str, guarded) -> bool:
        """Ask Flagsmith whether this dashboard login can read the flag; cached for a minute."""
        key = (auth, guarded.feature_id)
        if time.monotonic() - allowed.get(key, -1e9) < 60:
            return True
        try:
            c = conn_cls(up.hostname, up.port, timeout=15)
            c.request("GET", f"/api/v1/projects/{guarded.project_id}/features/{guarded.feature_id}/",
                      headers={"Authorization": auth, "Host": up.netloc})
            ok = c.getresponse().status == 200
            c.close()
        except OSError:
            return False
        if ok:
            allowed[key] = time.monotonic()
        return ok

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "schema-guard"

        def _body(self) -> bytes | None:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                chunks = []
                while True:
                    size = int(self.rfile.readline().strip() or b"0", 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                return b"".join(chunks)
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else None

        def _send(self, status: int, body: bytes, headers: list[tuple[str, str]]) -> None:
            self.send_response(status)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _handle(self) -> None:
            body = self._body()
            if self.path.split("?")[0] == NOTICE_PATH:
                return self._send(200, notice, [("Content-Type", "application/javascript"),
                                                ("Cache-Control", "no-cache")])
            if self.path.split("?")[0] == "/__schema-guard/health":
                return self._send(200, b'{"status":"ok"}', [("Content-Type", "application/json")])
            if self.path.split("?")[0] == "/__schema-guard/check" and self.command == "POST":
                return self._live_check(body)
            write = parse(self.command, self.path, body)
            if write:
                try:
                    verdict = gate.decide(write)
                except Exception as e:  # never let an internal error silently allow a write
                    log("error", path=write.path, error=repr(e))
                    verdict = type("V", (), {"allowed": False, "message":
                                   f"Schema Guard could not check this change ({e.__class__.__name__}); it was refused.",
                                   "flag": None, "where": None, "value": None})()
                if not verdict.allowed:
                    log("refused", method=self.command, path=write.path, flag=verdict.flag,
                        where=verdict.where, reason=verdict.message)
                    if on_refuse:
                        on_refuse(write, verdict)
                    out = json.dumps({"detail": verdict.message,
                                      "feature_state_value": [verdict.message],
                                      "schema_guard": {"flag": verdict.flag, "where": verdict.where}}).encode()
                    return self._send(400, out, [("Content-Type", "application/json"),
                                                 ("X-Schema-Guard", "refused")])
            self._forward(body, write)

        def _live_check(self, body: bytes | None) -> None:
            """The dashboard's check-as-you-type: {"feature": id, "value": "..."} -> ok / problem."""
            def reply(code: int, data: dict) -> None:
                self._send(code, json.dumps(data).encode(), [("Content-Type", "application/json"),
                                                             ("Cache-Control", "no-store")])
            try:
                req = json.loads(body or b"{}")
                if "feature" in req:
                    g = gate.registry.get(int(req["feature"]))
                else:   # identity pages name the flag but not its id
                    pid, name = int(req["project"]), str(req["name"])
                    g = next((x for x in gate.registry.all() if x.project_id == pid and x.name == name), None)
            except (ValueError, KeyError, TypeError):
                return reply(400, {"detail": "expected {\"feature\": id} or {\"project\": id, \"name\": flag}"
                                             " with \"value\""})
            auth = self.headers.get("Authorization", "")
            if g is None:
                return reply(200, {"guarded": False})
            if not auth or not may_read(auth, g):
                return reply(403, {"detail": "not allowed to read this flag"})
            problem = check(req.get("value"), g.schema)
            return reply(200, {"guarded": True, "flag": g.name, "ok": problem is None, "problem": problem,
                               "schema": g.schema})

        def _forward(self, body: bytes | None, write) -> None:
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            headers["Host"] = up.netloc
            headers["X-Forwarded-For"] = self.client_address[0]
            headers["X-Forwarded-Host"] = self.headers.get("Host", "")
            try:
                c = conn_cls(up.hostname, up.port, timeout=60)
                c.request(self.command, self.path, body=body, headers=headers)
                r = c.getresponse()
                data = r.read()
                status, rh = r.status, r.getheaders()
                c.close()
            except OSError as e:
                return self._send(502, json.dumps({"detail": f"Flagsmith unreachable: {e}"}).encode(),
                                  [("Content-Type", "application/json")])
            if write and status < 300:
                if write.new_schema is not None:
                    gate.registry.invalidate()
                log("allowed", method=self.command, path=write.path, status=status, values=len(write.values))
            ctype = next((v for k, v in rh if k.lower() == "content-type"), "")
            if "text/html" in ctype and not self.path.startswith("/api/") and b"</head>" in data:
                data = data.replace(b"</head>", NOTICE_TAG + b"</head>", 1)
            out = [(k, v) for k, v in rh if k.lower() not in HOP | {"content-encoding"}]
            self._send(status, data, out)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _handle

        def log_message(self, *a):
            pass

    return Handler


def serve(gate: Gate, upstream: str, host: str = "0.0.0.0", port: int = 8080, on_refuse=None) -> None:
    srv = ThreadingHTTPServer((host, port), make_handler(gate, upstream, on_refuse))
    srv.daemon_threads = True
    log("listening", address=f"{host}:{port}", upstream=upstream)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
