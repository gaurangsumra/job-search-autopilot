#!/usr/bin/env python3
"""
Config + schema layer: templates parse; a filled profile drives the gate to the
expected decisions; the template scorecards actually score a role; and cli init
copies templates without clobbering existing files. No personal data.
"""
import json
import os
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from gate import GateConfig, evaluate  # noqa: E402
from fit_score import ScoringConfig, apply_assessment  # noqa: E402
import config as cfg  # noqa: E402

CONFIG = os.path.join(ROOT, "config")
DATA = os.path.join(ROOT, "data")


def test_all_templates_parse():
    for name in ("profile.template.yml", "portals.template.yml", "scoring.template.yml"):
        yaml.safe_load(open(os.path.join(CONFIG, name), encoding="utf-8"))
    for name in ("company-limits.template.json",):
        json.load(open(os.path.join(CONFIG, name), encoding="utf-8"))
    json.load(open(os.path.join(DATA, "evidence.template.json"), encoding="utf-8"))
    yaml.safe_load(open(os.path.join(DATA, "answer-bank.template.yml"), encoding="utf-8"))
    json.load(open(os.path.join(CONFIG, "form-schema.json"), encoding="utf-8"))


# A filled profile (fictional) that the gate should honor end to end.
FILLED_PROFILE = {
    "comp_floor": 160000,
    "resume": {"standing_pdf": "resume.pdf"},
    "autosubmit": {"fit_threshold": 4.3, "liveness_max_age_hours": 24,
                   "auto_submit_top_n": 5, "caps": {"daily": 5, "per_company": 2}},
}


def _good_app():
    from datetime import datetime, timezone, timedelta
    now = datetime(2026, 6, 25, 12, 0, tzinfo=timezone.utc)
    fresh = (now - timedelta(hours=2)).isoformat()

    def field(key, **kw):
        base = dict(key=key, type="short", required=True, confidence="verified",
                    value="x", requires_personalization=False, gate=False)
        base.update(kw)
        return base
    app = dict(company="Acme", role="PM", url="https://x", fit_score=4.3,
               fit_decision="auto_stage", rank=1, on_target_list=False,
               live_checked_at=fresh,
               resume={"tailored": False, "pdf_stale": False, "pdf_path": "resume.pdf"},
               fields=[field("First name"), field("Resume", type="file", value="resume.pdf")])
    return app, now


def test_filled_profile_gate_auto_submits_a_clean_app():
    gc = GateConfig.from_profile(FILLED_PROFILE)
    app, now = _good_app()
    r = evaluate(app, config=gc, now=now)
    assert r.eligible and r.decision == "auto_submit", r.failures + r.hard_stops


def test_gate_config_defaults_fail_closed_without_profile():
    # No standing_pdf configured => resume_standing can never pass => review.
    app, now = _good_app()
    r = evaluate(app, config=GateConfig(), now=now)
    assert not r.eligible and "resume_standing" in r.failures


def test_template_scorecards_score_a_role():
    scoring = ScoringConfig.from_config(
        yaml.safe_load(open(os.path.join(CONFIG, "scoring.template.yml"), encoding="utf-8")))
    assert "generalist" in scoring.scorecards
    evidence = json.load(open(os.path.join(DATA, "evidence.template.json"), encoding="utf-8"))
    job = dict(companyName="Acme", title="Generalist", description="Do the work.",
               jd_status="enriched")
    assessment = dict(role_family="generalist",
                      dimension_ratings={d: 4 for d in scoring.scorecards["generalist"]},
                      confidence="high",
                      requirements=[dict(requirement="Core skill", criticality="core",
                                         type="skill", rating=4, evidence_ids=["E1"])])
    r = apply_assessment(job, assessment, evidence, scoring)
    assert r["fit_score"] == 5.0 and r["fit_decision"] == "auto_stage"


def test_cli_init_copies_without_clobber(tmp_path):
    # Build a template map rooted in tmp_path to avoid touching the repo.
    src = os.path.join(CONFIG, "profile.template.yml")
    dest = tmp_path / "profile.yml"
    results = cfg.init_configs({src: str(dest)})
    assert (str(dest), "created") in results and dest.exists()
    # second run must not clobber
    dest.write_text("EDITED", encoding="utf-8")
    results2 = cfg.init_configs({src: str(dest)})
    assert (str(dest), "skipped") in results2
    assert dest.read_text(encoding="utf-8") == "EDITED"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
