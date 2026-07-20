#!/usr/bin/env python3
"""
cli.py — single entrypoint for the deterministic core.

    autopilot init             copy config/data templates into place (no clobber)
    autopilot gate APP.json    run the auto-submit gate on one parsed form
    autopilot stats            application-store counts
    autopilot version

Discovery (scan), pre-fill, outreach, and the digest are driven by the skill
layer and land in later phases; this CLI covers the deterministic core so the
gate and store are usable standalone.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import config as cfg          # noqa: E402
from gate import evaluate, load_gate_config  # noqa: E402


def cmd_init(args) -> int:
    for dest, action in cfg.init_configs():
        rel = os.path.relpath(dest, cfg.ROOT)
        print(("  created " if action == "created" else "  exists  ") + rel)
    print("init done. Fill in config/profile.yml, config/scoring.yml, "
          "data/evidence.json, and data/answer-bank.yml.")
    return 0


def cmd_gate(args) -> int:
    with open(args.application, encoding="utf-8") as fh:
        app = json.load(fh)
    r = evaluate(app, config=load_gate_config())
    print(json.dumps({"eligible": r.eligible, "decision": r.decision,
                      "failures": r.failures, "hard_stops": r.hard_stops}, indent=2))
    return 0 if r.eligible else 1


def cmd_stats(args) -> int:
    from store import Store
    with Store() as s:
        seen = s.conn.execute("SELECT COUNT(*) n FROM seen_urls").fetchone()["n"]
        apps = s.conn.execute("SELECT COUNT(*) n FROM applications").fetchone()["n"]
        sub = s.conn.execute(
            "SELECT COUNT(*) n FROM applications WHERE status='submitted'").fetchone()["n"]
    print("seen_urls=%d  applications=%d  submitted=%d" % (seen, apps, sub))
    return 0


def cmd_version(args) -> int:
    print("job-search-autopilot 0.1.0")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="autopilot", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="copy config/data templates into place").set_defaults(fn=cmd_init)
    g = sub.add_parser("gate", help="run the auto-submit gate on a parsed form")
    g.add_argument("application", help="path to a form JSON (config/form-schema.json)")
    g.set_defaults(fn=cmd_gate)
    sub.add_parser("stats", help="application-store counts").set_defaults(fn=cmd_stats)
    sub.add_parser("version").set_defaults(fn=cmd_version)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
