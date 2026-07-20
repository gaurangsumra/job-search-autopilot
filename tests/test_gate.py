#!/usr/bin/env python3
"""
Gate logic tests. Run with: python3 career-ops/tests/test_gate.py
(Also pytest-discoverable: each test_* function asserts.)

These are the assertions that keep a bad application from auto-submitting.
Every hard stop and every soft gate has a test that proves it blocks.
"""
import os
import sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from gate import evaluate, GateConfig  # noqa: E402

# Personal constants replaced by a neutral test config (clean-room rule).
CFG = GateConfig(standing_pdf="resume.pdf", comp_floor=160000)
STANDING_PDF = CFG.standing_pdf

NOW = datetime(2026, 6, 25, 12, 0, tzinfo=timezone.utc)
FRESH = (NOW - timedelta(hours=2)).isoformat()
STALE = (NOW - timedelta(hours=30)).isoformat()


def _field(key, **kw):
    base = dict(key=key, type="short", required=True, confidence="verified",
                value="x", requires_personalization=False, gate=False)
    base.update(kw)
    return base


def _good_app(**overrides):
    """A fully covered, untailored, live, in-band application — the eligible baseline."""
    app = dict(
        company="Acme", role="Product Manager", url="https://x",
        fit_score=4.3, fit_decision="auto_stage", rank=1,
        on_target_list=False, live_checked_at=FRESH,
        resume={"tailored": False, "pdf_stale": False, "pdf_path": STANDING_PDF},
        fields=[
            _field("First name"),
            _field("Email", value="you@example.com"),
            _field("Authorized to work in the US?", type="select", value="Yes"),
            _field("Require sponsorship?", type="select", value="No"),
            _field("Why Acme?", type="essay",
                   requires_personalization=True, personalization_verified=True),
            _field("Proudest achievement", type="essay"),
            _field("Resume", type="file", value=STANDING_PDF),
        ],
    )
    app.update(overrides)
    return app


def test_good_app_is_eligible():
    r = evaluate(_good_app(), now=NOW, config=CFG, daily_count=0, company_count=0)
    assert r.eligible, r.failures + r.hard_stops
    assert r.decision == "auto_submit"


def test_high_numeric_fit_without_evidence_decision_is_not_eligible():
    r = evaluate(_good_app(fit_decision=None), now=NOW, config=CFG)
    assert not r.eligible
    assert "fit_threshold" in r.failures


def test_cover_letter_hard_stops():
    app = _good_app()
    app["fields"].append(_field("Cover letter", type="essay"))
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "cover_letter_required" in r.hard_stops


def test_optional_cover_letter_does_not_hard_stop():
    # An OPTIONAL cover letter must not block (real-world false-positive fix).
    app = _good_app()
    app["fields"].append(_field("Cover Letter", type="file", required=False, value=None))
    r = evaluate(app, now=NOW, config=CFG)
    assert "cover_letter_required" not in r.hard_stops
    assert r.eligible, r.failures + r.hard_stops


def test_required_cover_letter_still_hard_stops():
    app = _good_app()
    app["fields"].append(_field("Cover Letter", type="file", required=True))
    r = evaluate(app, now=NOW, config=CFG)
    assert "cover_letter_required" in r.hard_stops


def test_low_fit_blocks():
    r = evaluate(_good_app(fit_score=3.5), now=NOW, config=CFG)
    assert not r.eligible and "fit_threshold" in r.failures


def test_stale_link_blocks():
    r = evaluate(_good_app(live_checked_at=STALE), now=NOW, config=CFG)
    assert not r.eligible and "live" in r.failures


def test_missing_liveness_blocks():
    r = evaluate(_good_app(live_checked_at=None), now=NOW, config=CFG)
    assert not r.eligible and "live" in r.failures


def test_tailored_resume_blocks():
    app = _good_app()
    app["resume"]["tailored"] = True
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "resume_standing" in r.failures


def test_stale_pdf_blocks():
    app = _good_app()
    app["resume"]["pdf_stale"] = True
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "resume_standing" in r.failures


def test_novel_freetext_blocks():
    app = _good_app()
    app["fields"].append(_field("Describe a conflict with your manager",
                                type="essay", confidence="none", value=None))
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible
    assert "no_novel_freetext" in r.failures and "full_bank_coverage" in r.failures


def test_personalization_debt_blocks():
    app = _good_app()
    for f in app["fields"]:
        if f["key"] == "Why Acme?":
            f["personalization_verified"] = False
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "no_personalization_debt" in r.failures


def test_unverified_field_breaks_coverage():
    app = _good_app()
    app["fields"][0]["confidence"] = "draft"
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "full_bank_coverage" in r.failures


def test_required_field_missing_value_blocks():
    app = _good_app()
    app["fields"][0]["value"] = ""   # required but empty
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "full_bank_coverage" in r.failures


def test_eeo_required_no_decline_hard_stops():
    app = _good_app()
    app["fields"].append(dict(key="Gender", type="eeo", required=True,
                              has_decline_option=False, confidence="verified",
                              value=None, gate=True, requires_personalization=False))
    r = evaluate(app, now=NOW, config=CFG)
    assert not r.eligible and "eeo_required_no_decline" in r.hard_stops


def test_eeo_with_decline_is_fine():
    app = _good_app()
    app["fields"].append(dict(key="Gender", type="eeo", required=True,
                              has_decline_option=True, confidence="verified",
                              value="Decline to self-identify", gate=True,
                              requires_personalization=False))
    r = evaluate(app, now=NOW, config=CFG)
    assert r.eligible, r.failures + r.hard_stops


def test_volume_cap_daily_blocks():
    r = evaluate(_good_app(), now=NOW, config=CFG, daily_count=5, company_count=0)
    assert not r.eligible and "volume_cap" in r.failures


def test_volume_cap_per_company_blocks():
    r = evaluate(_good_app(), now=NOW, config=CFG, daily_count=0, company_count=2)
    assert not r.eligible and "volume_cap" in r.failures


def test_login_required_no_credential_hard_stops():
    r = evaluate(_good_app(login_required=True, has_stored_credential=False), now=NOW, config=CFG)
    assert not r.eligible and "login_required_no_credential" in r.hard_stops


def test_assessment_hard_stops():
    r = evaluate(_good_app(has_assessment=True), now=NOW, config=CFG)
    assert not r.eligible and "assessment_or_test_linked" in r.hard_stops


def test_visible_captcha_hard_stops():
    r = evaluate(_good_app(has_captcha=True, captcha_interactive=True), now=NOW, config=CFG)
    assert not r.eligible and "captcha_present" in r.hard_stops


def test_invisible_captcha_does_not_hard_stop():
    # Invisible reCAPTCHA v3: token present, no human challenge.
    r = evaluate(_good_app(has_captcha=True, captcha_interactive=False), now=NOW, config=CFG)
    assert "captcha_present" not in r.hard_stops
    assert r.eligible, r.failures + r.hard_stops


def test_salary_below_floor_hard_stops():
    r = evaluate(_good_app(required_salary_number=120000), now=NOW, config=CFG)
    assert not r.eligible and "required_salary_below_floor" in r.hard_stops


def test_offlist_high_fit_passes_target_gate():
    # Not on the target list, but fit 4.3 satisfies target_list (OR fit).
    r = evaluate(_good_app(on_target_list=False, fit_score=4.3), now=NOW, config=CFG)
    assert "target_list" not in r.failures


def test_optional_blank_field_does_not_block():
    # An unmapped OPTIONAL field left blank must not break coverage.
    app = _good_app()
    app["fields"].append(_field("How did you hear about us?", type="short",
                                required=False, confidence="none", value=None))
    r = evaluate(app, now=NOW, config=CFG)
    assert "full_bank_coverage" not in r.failures
    assert r.eligible, r.failures + r.hard_stops


def test_filled_optional_must_be_verified():
    # If we DO put a value in an optional field, it must be verified.
    app = _good_app()
    app["fields"].append(_field("Pronouns", type="short",
                                required=False, confidence="none", value="they/them"))
    r = evaluate(app, now=NOW, config=CFG)
    assert "full_bank_coverage" in r.failures


def test_empty_fields_fails_closed():
    r = evaluate(_good_app(fields=[]), now=NOW, config=CFG)
    assert not r.eligible and "full_bank_coverage" in r.failures


def test_unranked_role_cannot_auto_submit():
    # Fail closed: a role with no rank never auto-submits, however good its fit.
    r = evaluate(_good_app(rank=None), now=NOW, config=CFG)
    assert not r.eligible and "top_n_rank" in r.failures


def test_rank_outside_top5_blocks():
    # A #6 role that scraped the fit threshold must NOT auto-fire (false-positive guard).
    r = evaluate(_good_app(rank=6, fit_score=4.3), now=NOW, config=CFG)
    assert not r.eligible and "top_n_rank" in r.failures


def test_rank_at_top5_boundary_passes():
    r = evaluate(_good_app(rank=5), now=NOW, config=CFG)
    assert r.eligible, r.failures + r.hard_stops
    assert "top_n_rank" not in r.failures


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{passed}/{len(fns)} passed")
    sys.exit(0 if passed == len(fns) else 1)
