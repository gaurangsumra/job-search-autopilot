#!/usr/bin/env python3
"""
Spec-sync: the human-readable config/autosubmit-rules.yml must name exactly the
gates gate.py enforces. If a gate is added/renamed in code without updating the
spec (or vice versa), this fails — the spec can never quietly drift from runtime.
"""
import os
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from gate import SOFT_GATE_IDS, HARD_STOP_IDS  # noqa: E402

SPEC = os.path.join(os.path.dirname(__file__), "..", "config", "autosubmit-rules.yml")


def _spec():
    with open(SPEC, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_soft_gate_ids_match():
    spec = _spec()
    ids = {g["id"] for g in spec["tiers"]["auto_submit"]["gates"]}
    assert ids == set(SOFT_GATE_IDS), ids ^ set(SOFT_GATE_IDS)


def test_hard_stop_ids_match():
    spec = _spec()
    ids = {h["id"] for h in spec["hard_stops"]}
    assert ids == set(HARD_STOP_IDS), ids ^ set(HARD_STOP_IDS)


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
