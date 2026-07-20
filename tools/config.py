#!/usr/bin/env python3
"""
config.py — resolve and load the user's config/data files.

Central place for paths and loaders so the CLI, gate, scorer, and reconciler
all agree on where config/profile.yml, config/scoring.yml, data/evidence.json,
and data/answer-bank.yml live. Pure stdlib except an optional PyYAML for the
.yml files (JSON needs nothing).
"""
from __future__ import annotations

import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
CONFIG_DIR = os.path.join(ROOT, "config")
DATA_DIR = os.path.join(ROOT, "data")

# template -> live filename. `cli init` copies each, never clobbering an existing
# live file. autosubmit-rules.yml and form-schema.json ship ready-to-use.
TEMPLATE_MAP = {
    os.path.join(CONFIG_DIR, "profile.template.yml"): os.path.join(CONFIG_DIR, "profile.yml"),
    os.path.join(CONFIG_DIR, "portals.template.yml"): os.path.join(CONFIG_DIR, "portals.yml"),
    os.path.join(CONFIG_DIR, "scoring.template.yml"): os.path.join(CONFIG_DIR, "scoring.yml"),
    os.path.join(CONFIG_DIR, "company-limits.template.json"): os.path.join(CONFIG_DIR, "company-limits.json"),
    os.path.join(DATA_DIR, "evidence.template.json"): os.path.join(DATA_DIR, "evidence.json"),
    os.path.join(DATA_DIR, "answer-bank.template.yml"): os.path.join(DATA_DIR, "answer-bank.yml"),
}


def load_yaml(path: str) -> dict:
    import yaml  # type: ignore
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_profile(path: str = "") -> dict:
    return load_yaml(path or os.path.join(CONFIG_DIR, "profile.yml"))


def load_evidence(path: str = "") -> dict:
    return load_json(path or os.path.join(DATA_DIR, "evidence.json"))


def init_configs(template_map: dict | None = None) -> list:
    """Copy every template to its live filename, skipping any that already
    exist. Returns a list of (dest, action) where action is 'created'|'skipped'."""
    import shutil
    template_map = template_map or TEMPLATE_MAP
    results = []
    for src, dest in template_map.items():
        if not os.path.exists(src):
            continue
        if os.path.exists(dest):
            results.append((dest, "skipped"))
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
        results.append((dest, "created"))
    return results
