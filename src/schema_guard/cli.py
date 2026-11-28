"""schema-guard: keep broken remote config out of Flagsmith."""

from __future__ import annotations

import argparse
import json
import os
import sys
from urllib.parse import urlsplit

from .flagsmith import Client, FlagsmithError, Registry, schema_from_metadata
from .infer import infer
from .ops import find_feature, remove_schema, scan, set_schema, stored_values
from .validate import check

EXIT_OK, EXIT_INVALID, EXIT_ERROR = 0, 1, 2


def scoped_key_var(api_url: str) -> str:
    """The Flagsmith CLI's host-scoped key variable, e.g. FLAGSMITH_API_KEY_localhost_8000."""
    netloc = urlsplit(api_url if "://" in api_url else f"https://{api_url}").netloc.lower()
    netloc = netloc.split("@")[-1].replace("[", "").replace("]", "")
    return "FLAGSMITH_API_KEY_" + netloc.replace("-", "__").replace(".", "_").replace(":", "_")


def client_from_env(url: str | None = None) -> Client:
    url = (url or os.environ.get("FLAGSMITH_API_URL") or "http://localhost:8000").rstrip("/")
    if url.endswith("/api/v1"):
        url = url[: -len("/api/v1")]
    key = os.environ.get(scoped_key_var(url)) or os.environ.get("FLAGSMITH_API_KEY")
    if not key:
        raise FlagsmithError(f"set {scoped_key_var(url)} (or FLAGSMITH_API_KEY) to an organisation API key")
    return Client(url, key)


def _out(args, data: object, text: str) -> None:
    print(json.dumps(data, indent=2, default=str) if args.json else text)


def cmd_serve(args) -> int:
    from .gate import Gate
    from .server import serve

    upstream = args.upstream or os.environ.get("SCHEMA_GUARD_UPSTREAM") or os.environ.get("FLAGSMITH_API_URL") \
        or "http://localhost:8000"
    client = client_from_env(upstream)
    registry = Registry(client, ttl=float(os.environ.get("SCHEMA_GUARD_CACHE_SECONDS", "5")), background=True)
    registry.refresh()
    allow = os.environ.get("SCHEMA_GUARD_ALLOW_IMPORTS", "") in ("1", "true", "yes")
    every = float(os.environ.get("SCHEMA_GUARD_SCAN_SECONDS", "0"))
    if every > 0:
        _start_watch(client_from_env(upstream), every, args.project)
    serve(Gate(client, registry, allow_opaque=allow), upstream, args.host, args.port)
    return EXIT_OK


def _start_watch(client: Client, every: float, project: str | None) -> None:
    """Re-scan every `every` seconds and mirror the result into Flagsmith's Feature Health."""
    import threading
    import time

    from .health import HealthReporter
    from .server import log

    reporter = HealthReporter(client)

    def loop() -> None:
        while True:
            try:
                results = scan(client, project)
                for flag, env, status in reporter.report(results):
                    log("health", flag=flag, environment=env, status=status)
            except Exception as e:  # keep watching; Flagsmith may be restarting
                log("error", during="scan", error=repr(e))
            time.sleep(every)

    threading.Thread(target=loop, name="schema-guard-scan", daemon=True).start()


def cmd_set(args) -> int:
    c = client_from_env()
    f = find_feature(c, args.flag, args.project)
    raw = sys.stdin.read() if args.schema == "-" else open(args.schema).read()
    bad = set_schema(c, f, json.loads(raw), force=args.force)
    if bad and not args.force:
        _out(args, {"saved": False, "violations": [{"environment": s.environment, "where": s.where,
                                                     "problem": p} for s, p in bad]},
             f"Not saved: {len(bad)} value(s) {args.flag} serves today break this schema:\n" +
             "\n".join(f"  {s.environment} / {s.where}: {p}" for s, p in bad) +
             "\nFix them first, or pass --force to save anyway.")
        return EXIT_INVALID
    _out(args, {"saved": True, "flag": args.flag}, f"Schema saved on {args.flag}. Schema Guard enforces it now.")
    return EXIT_OK


def cmd_show(args) -> int:
    c = client_from_env()
    f = find_feature(c, args.flag, args.project)
    _, schema = schema_from_metadata(f.get("metadata"))
    if schema is None:
        _out(args, {"flag": args.flag, "schema": None}, f"{args.flag} has no schema.")
        return EXIT_INVALID
    _out(args, schema, json.dumps(schema, indent=2))
    return EXIT_OK


def cmd_remove(args) -> int:
    c = client_from_env()
    removed = remove_schema(c, find_feature(c, args.flag, args.project))
    _out(args, {"removed": removed}, "Schema removed." if removed else f"{args.flag} had no schema.")
    return EXIT_OK


def cmd_infer(args) -> int:
    c = client_from_env()
    f = find_feature(c, args.flag, args.project)
    values = [s.value for s in stored_values(c, f)]
    if not values:
        print(f"{args.flag} has no values to learn from.", file=sys.stderr)
        return EXIT_INVALID
    print(json.dumps(infer(values, args.format), indent=2))
    return EXIT_OK


def cmd_check(args) -> int:
    """Check a candidate value without changing anything (the agent skill's dry run)."""
    c = client_from_env()
    f = find_feature(c, args.flag, args.project)
    _, schema = schema_from_metadata(f.get("metadata"))
    value = sys.stdin.read() if args.value == "-" else args.value
    if schema is None:
        _out(args, {"flag": args.flag, "schema": False, "ok": True}, f"{args.flag} has no schema; nothing to check.")
        return EXIT_OK
    problem = check(value, schema)
    _out(args, {"flag": args.flag, "schema": True, "ok": problem is None, "problem": problem},
         "OK: the value matches the schema." if problem is None else f"Invalid: {problem}")
    return EXIT_OK if problem is None else EXIT_INVALID


def cmd_scan(args) -> int:
    """Check every value guarded flags serve today. Exit 1 if any break their schema."""
    c = client_from_env()
    results = scan(c, args.project)
    bad = sum(r.problem is not None for r in results)
    sent = []
    if args.report_health:
        from .health import HealthReporter
        sent = HealthReporter(c).report(results)
    if args.json:
        print(json.dumps({"checked": len(results), "invalid": bad, "health_events": sent,
                          "results": [vars(r) | {"ok": r.problem is None} for r in results]}, indent=2))
    else:
        for r in results:
            if r.problem or args.verbose:
                mark = "ok " if r.problem is None else "BAD"
                print(f"{mark} {r.flag:<24} {r.environment:<12} {r.where:<26} {r.problem or ''}")
        flags = len({(r.project_id, r.flag) for r in results})
        print(f"{len(results)} value(s) across {flags} guarded flag(s): {bad} invalid.")
        for flag, env, status in sent:
            print(f"Feature Health: {flag} in {env} is now {status}.")
    return EXIT_INVALID if bad else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="schema-guard", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the gate in front of Flagsmith")
    s.add_argument("--upstream", help="Flagsmith URL (default: SCHEMA_GUARD_UPSTREAM or FLAGSMITH_API_URL)")
    s.add_argument("--host", default=os.environ.get("SCHEMA_GUARD_HOST", "0.0.0.0"))
    s.add_argument("--port", type=int, default=int(os.environ.get("SCHEMA_GUARD_PORT", "8080")))
    s.add_argument("--project", default=os.environ.get("SCHEMA_GUARD_PROJECT"),
                   help="only scan this project (for SCHEMA_GUARD_SCAN_SECONDS)")
    s.set_defaults(fn=cmd_serve)

    for name, fn, help_ in [("set", cmd_set, "attach a JSON Schema to a flag"),
                            ("show", cmd_show, "print a flag's schema"),
                            ("remove", cmd_remove, "remove a flag's schema"),
                            ("infer", cmd_infer, "draft a schema from the flag's current values"),
                            ("check", cmd_check, "check a value against a flag's schema (changes nothing)")]:
        s = sub.add_parser(name, help=help_)
        s.add_argument("flag")
        if name == "set":
            s.add_argument("schema", help="schema file, or - for stdin")
            s.add_argument("--force", action="store_true", help="save even if current values break it")
        if name == "infer":
            s.add_argument("--format", choices=["json", "yaml", "toml"], default="json",
                           help="the values are JSON (default), YAML or TOML text")
        if name == "check":
            s.add_argument("value", help="the candidate value, or - for stdin")
        s.add_argument("--project")
        s.add_argument("--json", action="store_true")
        s.set_defaults(fn=fn)

    s = sub.add_parser("scan", help="check every value guarded flags serve today (CI-friendly exit code)")
    s.add_argument("--project")
    s.add_argument("--json", action="store_true")
    s.add_argument("-v", "--verbose", action="store_true", help="also list values that pass")
    s.add_argument("--report-health", action="store_true",
                   help="mark flags Unhealthy (or Healthy again) in Flagsmith's Feature Health")
    s.set_defaults(fn=cmd_scan)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except FlagsmithError as e:
        print(f"schema-guard: {e}", file=sys.stderr)
        return EXIT_ERROR
    except (OSError, ValueError) as e:
        print(f"schema-guard: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
