#!/usr/bin/env python3
"""
fit_score tests — the deterministic routing math. A model produces ratings;
these prove Python's weights, caps, coverage, and routing behave, using a
synthetic scorecard and evidence bank (no personal data)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from fit_score import ScoringConfig, apply_assessment  # noqa: E402

CFG = ScoringConfig(
    scorecards={"general": {"a": 50, "b": 50}},
    specialist_patterns={"security": [r"\bcryptography\b", r"\bprodsec\b"]},
    default_family="general",
)
EVIDENCE = {
    "profile_version": "test-v1",
    "evidence": [
        {"id": "E1", "tags": ["security"], "text": "shipped an auth system"},
        {"id": "E2", "tags": ["product"], "text": "ran a product team"},
    ],
    "application_preferences": {
        "target_companies": ["Acme"],
        "target_compensation": 200000,
        "minimum_compensation": 150000,
    },
}


def _job(**kw):
    base = dict(companyName="Beta", title="Product Manager",
                description="Build product for customers.", jd_status="enriched")
    base.update(kw)
    return base


def _assess(**kw):
    base = dict(role_family="general", dimension_ratings={"a": 4, "b": 4},
                confidence="high",
                requirements=[dict(requirement="Own product roadmap",
                                   criticality="critical", type="skill",
                                   rating=4, evidence_ids=["E2"])])
    base.update(kw)
    return base


def test_clean_high_fit_auto_stages():
    r = apply_assessment(_job(), _assess(), EVIDENCE, CFG)
    assert r["fit_score"] == 5.0, r["fit_score"]
    assert r["fit_decision"] == "auto_stage", r["fit_audit"]["caps"]


def test_unenriched_jd_is_needs_review_and_zero():
    r = apply_assessment(_job(jd_status="needs_jd_review"), _assess(), EVIDENCE, CFG)
    assert r["fit_score"] == 0.0 and r["fit_decision"] == "needs_jd_review"


def test_critical_gap_caps_and_blocks_auto_stage():
    a = _assess(requirements=[dict(requirement="Deep infra", criticality="critical",
                                   type="skill", rating=2, evidence_ids=["E2"])])
    r = apply_assessment(_job(), a, EVIDENCE, CFG)
    assert r["fit_decision"] != "auto_stage"
    assert r["fit_score"] <= 3.2
    assert "unsupported critical requirement" in r["fit_audit"]["caps"]


def test_positive_claim_without_evidence_is_downgraded():
    a = _assess(requirements=[dict(requirement="Ran growth", criticality="core",
                                   type="skill", rating=4, evidence_ids=[])])
    r = apply_assessment(_job(), a, EVIDENCE, CFG)
    assert r["fit_audit"]["requirements"][0]["rating"] == 1


def test_invalid_evidence_id_recorded_and_confidence_low():
    a = _assess(requirements=[dict(requirement="X", criticality="core",
                                   type="skill", rating=4, evidence_ids=["E9"])])
    r = apply_assessment(_job(), a, EVIDENCE, CFG)
    assert "E9" in r["fit_audit"]["invalid_evidence_ids"]
    assert r["fit_confidence"] == "low"


def test_specialist_gap_caps_when_domain_uncited():
    job = _job(description="Requires cryptography and prodsec depth across systems.")
    r = apply_assessment(job, _assess(), EVIDENCE, CFG)  # cites only E2 (product)
    assert "security" in r["fit_audit"]["specialist_gaps"]
    assert r["fit_decision"] != "auto_stage" and r["fit_score"] <= 3.2


def test_specialist_domain_cleared_when_cited():
    job = _job(description="Requires cryptography and prodsec depth across systems.")
    a = _assess(requirements=[dict(requirement="Security", criticality="critical",
                                   type="domain", rating=4, evidence_ids=["E1"])])
    r = apply_assessment(job, a, EVIDENCE, CFG)
    assert r["fit_audit"]["specialist_gaps"] == []


def test_body_seniority_conflict_caps():
    job = _job(description="We are seeking a seasoned Principal product leader.")
    r = apply_assessment(job, _assess(), EVIDENCE, CFG)
    assert r["fit_audit"]["seniority_conflict"] == "principal"
    assert r["fit_score"] <= 2.5 and r["fit_decision"] != "auto_stage"


def test_low_coverage_blocks_auto_stage_even_at_high_score():
    a = _assess(requirements=[dict(requirement="Own roadmap", criticality="core",
                                   type="skill", rating=1, evidence_ids=["E2"])])
    r = apply_assessment(_job(), a, EVIDENCE, CFG)
    assert r["fit_audit"]["required_coverage_pct"] < 85.0
    assert r["fit_decision"] == "review"


def test_target_company_bumps_priority_but_review_stays_capped():
    a = _assess(requirements=[dict(requirement="Own roadmap", criticality="core",
                                   type="skill", rating=1, evidence_ids=["E2"])])
    r = apply_assessment(_job(companyName="Acme"), a, EVIDENCE, CFG)
    assert r["fit_decision"] == "review"
    assert r["application_priority_score"] <= 79
    assert "target company" in r["fit_audit"]["application_priority_reasons"]


def test_below_floor_comp_penalizes_priority():
    a = _assess()
    r = apply_assessment(_job(salaryMax=120000), a, EVIDENCE, CFG)
    assert "disclosed range is below compensation floor" in \
        r["fit_audit"]["application_priority_reasons"]


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
