#!/usr/bin/env python3
"""
Spec-sync for the scoring prompt: the JSON example in skill/prompts/fit_scoring.md
must be exactly what tools/fit_score.py consumes. If the prompt drifts from the
scorer's contract — a renamed scorecard dimension, a dropped field, an uncited
positive rating — one of these fails, so the human-facing prompt can never
quietly promise output the deterministic scorer won't accept.

Mirrors tests/test_spec_sync.py (which binds config/autosubmit-rules.yml to gate.py).
"""
import json
import os
import re
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import fit_score as F  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
PROMPT = os.path.join(ROOT, "skill", "prompts", "fit_scoring.md")
SCORING = os.path.join(ROOT, "config", "scoring.template.yml")
EVIDENCE = os.path.join(ROOT, "data", "evidence.template.json")


def _example_assessment() -> dict:
    text = open(PROMPT, encoding="utf-8").read()
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S)
    assert m, "fit_scoring.md must contain a ```json example assessment block"
    return json.loads(m.group(1))          # also asserts the example is valid JSON


def _scoring_cfg() -> "F.ScoringConfig":
    with open(SCORING, encoding="utf-8") as fh:
        return F.ScoringConfig.from_config(yaml.safe_load(fh))


def _evidence() -> dict:
    with open(EVIDENCE, encoding="utf-8") as fh:
        return json.load(fh)


def test_example_has_required_top_level_fields():
    a = _example_assessment()
    for key in ("role_family", "dimension_ratings", "requirements", "confidence"):
        assert key in a, key
    assert a["confidence"] in {"high", "medium", "low"}


def test_role_family_and_dimensions_match_a_scorecard():
    a = _example_assessment()
    cfg = _scoring_cfg()
    assert a["role_family"] in cfg.scorecards, a["role_family"]
    scorecard = cfg.scorecards[a["role_family"]]
    # the example must rate exactly the family's dimensions — no missing, no extra
    assert set(a["dimension_ratings"]) == set(scorecard), \
        set(a["dimension_ratings"]) ^ set(scorecard)
    for name, rating in a["dimension_ratings"].items():
        assert 0 <= rating <= 4, (name, rating)


def test_requirements_respect_limits_vocab_and_citation_rule():
    a = _example_assessment()
    reqs = a["requirements"]
    assert 1 <= len(reqs) <= 8, len(reqs)          # the prompt promises <= 8
    for r in reqs:
        assert r["criticality"] in F.CRITICALITIES, r["criticality"]
        assert 0 <= r["rating"] <= 4, r["rating"]
        assert isinstance(r["evidence_ids"], list)
        # the prompt's own rule: a rating >= 2 must cite real evidence
        if r["rating"] >= 2:
            assert r["evidence_ids"], r["requirement"]


def test_example_cites_only_shipped_evidence_ids():
    a = _example_assessment()
    valid = {e["id"] for e in _evidence()["evidence"]}
    for r in a["requirements"]:
        assert set(map(str, r["evidence_ids"])) <= valid, r["evidence_ids"]


def test_example_flows_through_the_deterministic_scorer():
    """The documented output must actually run through apply_assessment against
    the shipped templates and yield a valid routing decision — the real seam."""
    a = _example_assessment()
    cfg = _scoring_cfg()
    ev = _evidence()
    job = {"title": "Product Manager",
           "description": "Own a product area end to end and ship outcomes.",
           "jd_status": "enriched"}
    out = F.apply_assessment(job, a, ev, cfg)
    assert out["fit_decision"] in {"auto_stage", "review", "filtered", "needs_jd_review"}
    assert out["fit_confidence"] in {"high", "medium", "low"}
    assert isinstance(out["fit_score"], float)
    assert "fit_audit" in out and out["fit_audit"]["role_family"] == a["role_family"]
    # a cited, high-rated core requirement must survive (not be downgraded to 1)
    cited = [r for r in out["fit_audit"]["requirements"]
             if r["criticality"] == "core" and r["evidence_ids"]]
    assert any(r["rating"] >= 2 for r in cited)


def test_example_routes_as_the_prose_claims():
    """The worked example must actually land in `review` (no hard gate), matching
    the paragraph under it — so the canonical example a model imitates can't drift
    into a capped/filtered case while claiming high confidence."""
    a = _example_assessment()
    job = {"title": "Product Manager",
           "description": "Own a product area end to end and ship outcomes.",
           "jd_status": "enriched"}
    out = F.apply_assessment(job, a, _evidence(), _scoring_cfg())
    assert out["fit_decision"] == "review", out["fit_decision"]
    assert not out["fit_audit"]["critical_gaps"], out["fit_audit"]["critical_gaps"]
    assert not out["fit_audit"]["caps"], out["fit_audit"]["caps"]


def test_uncited_positive_rating_is_downgraded():
    """Binds the prompt's headline promise ('a rating >= 2 must cite evidence or
    it is downgraded to 1') to fit_score.py's actual behavior."""
    a = _example_assessment()
    # strip evidence from the first requirement that cites any and is rated >= 2
    stripped = json.loads(json.dumps(a))
    target = next(r for r in stripped["requirements"]
                  if r["rating"] >= 2 and r["evidence_ids"])
    req_text = target["requirement"]
    target["evidence_ids"] = []
    job = {"title": "Product Manager", "description": "Own a product area.",
           "jd_status": "enriched"}
    out = F.apply_assessment(job, stripped, _evidence(), _scoring_cfg())
    downgraded = next(r for r in out["fit_audit"]["requirements"]
                      if r["requirement"] == req_text)
    assert downgraded["rating"] == 1, downgraded["rating"]


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
