#!/usr/bin/env python3
"""
gate.py — the auto-submit gate, as executable, testable code.

`config/autosubmit-rules.yml` is the human-readable spec. THIS file is the
enforced implementation; the two must stay in sync (this one wins at runtime).
No third-party deps — pure stdlib so it runs anywhere and is unit-testable.

An application is represented as a plain dict (built from a rendered form via
skill/prompts/form_extraction.md, conforming to config/form-schema.json).
`evaluate()` returns a GateResult that says whether it may auto-submit and, if
not, exactly which gate(s) it failed.

Design rule: FAIL CLOSED. Any missing, malformed, or unknown value is treated as
a failure, never waved through.

Everything that is a fact about a particular person (comp floor, the standing
resume path, caps, thresholds) lives in GateConfig, loaded from config/profile.yml.
The DEFAULTS below fail closed on purpose: an unset standing_pdf ("") makes the
resume_standing gate fail until you configure it, and a comp_floor of 0 disables
the salary hard-stop until you set your own floor.
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field

from datetime import datetime, timezone

# --- Field/type vocabulary (from config/form-schema.json) -------------------
VERIFIED = "verified"
FREETEXT_TYPES = {"freetext", "textarea", "essay"}
EEO_TYPES = {"eeo", "demographic", "self_id"}


@dataclass(frozen=True)
class GateConfig:
    """Personalized gate parameters. Load from profile.yml via from_profile();
    the defaults fail closed so an unconfigured install never auto-submits."""
    fit_threshold: float = 4.3          # out of 5; the strong-apply floor
    liveness_max_age_hours: int = 24
    daily_cap: int = 5
    per_company_cap: int = 2
    auto_submit_top_n: int = 5          # only the day's N highest-scored roles
    comp_floor: int = 0                 # 0 disables the salary hard-stop
    standing_pdf: str = ""              # the pre-approved resume; "" => never standing

    @classmethod
    def from_profile(cls, profile: dict) -> "GateConfig":
        """Build from a parsed profile.yml. Reads the `autosubmit` block and the
        `resume.standing_pdf` / `comp_floor` fields; missing keys fall back to
        the fail-closed defaults."""
        a = (profile or {}).get("autosubmit") or {}
        caps = a.get("caps") or {}
        resume = (profile or {}).get("resume") or {}
        return cls(
            fit_threshold=float(a.get("fit_threshold", cls.fit_threshold)),
            liveness_max_age_hours=int(a.get("liveness_max_age_hours",
                                             cls.liveness_max_age_hours)),
            daily_cap=int(caps.get("daily", cls.daily_cap)),
            per_company_cap=int(caps.get("per_company", cls.per_company_cap)),
            auto_submit_top_n=int(a.get("auto_submit_top_n", cls.auto_submit_top_n)),
            comp_floor=int((profile or {}).get("comp_floor", cls.comp_floor)),
            standing_pdf=str(resume.get("standing_pdf", cls.standing_pdf) or ""),
        )


DEFAULTS = GateConfig()

# Canonical inventory of every id evaluate() can emit. tests/test_gate.py and
# the spec-sync check hold config/autosubmit-rules.yml against these — a gate
# added/renamed here without updating the spec (or vice versa) is caught.
SOFT_GATE_IDS = frozenset({
    "target_list", "fit_threshold", "live", "resume_standing",
    "full_bank_coverage", "no_personalization_debt", "no_open_gates",
    "no_novel_freetext", "volume_cap", "top_n_rank",
})
HARD_STOP_IDS = frozenset({
    "cover_letter_required", "referral_freetext_present",
    "assessment_or_test_linked", "login_required_no_credential",
    "captcha_present", "eeo_required_no_decline", "required_salary_below_floor",
})


@dataclass
class GateResult:
    eligible: bool
    decision: str                       # "auto_submit" | "review"
    failures: list = dc_field(default_factory=list)    # soft gate ids failed
    hard_stops: list = dc_field(default_factory=list)  # never-auto-submit triggers

    def __bool__(self) -> bool:
        return self.eligible


def _now(now):
    return now or datetime.now(timezone.utc)


def _parse_iso(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _field_covered(f: dict) -> bool:
    """Coverage rule (fail closed):
      - REQUIRED field: must be VERIFIED and have a value.
      - OPTIONAL field left blank: fine (skipped).
      - OPTIONAL field we DID fill: the value must be VERIFIED."""
    has_value = bool(str(f.get("value") or "").strip())
    if f.get("required"):
        return f.get("confidence") == VERIFIED and has_value
    if has_value:
        return f.get("confidence") == VERIFIED
    return True


def _is_open_gate(f: dict) -> bool:
    """A hard-fact field whose gate is still open. gate:true + unresolved value
    => blocking."""
    if not f.get("gate"):
        return False
    if f.get("type") in EEO_TYPES:
        return bool(f.get("required") and not f.get("has_decline_option", False))
    return f.get("confidence") != VERIFIED or not str(f.get("value") or "").strip()


def evaluate(app: dict, *, config: GateConfig = DEFAULTS, now=None,
             daily_count: int = 0, company_count: int = 0) -> GateResult:
    """Decide whether `app` may be auto-submitted. Returns a GateResult."""
    cfg = config or DEFAULTS
    now = _now(now)
    failures: list = []
    hard_stops: list = []
    fields = app.get("fields") or []

    # ---- HARD STOPS (never auto-submit, regardless of coverage) ------------
    if app.get("has_required_cover_letter") or any(
        "cover letter" in str(f.get("key", "")).lower() and f.get("required")
        for f in fields
    ):
        hard_stops.append("cover_letter_required")
    if app.get("has_referral_freetext"):
        hard_stops.append("referral_freetext_present")
    if app.get("has_assessment"):
        hard_stops.append("assessment_or_test_linked")
    if app.get("login_required") and not app.get("has_stored_credential"):
        hard_stops.append("login_required_no_credential")
    # Only a VISIBLE/interactive captcha is a human wall; invisible reCAPTCHA v3
    # presents no challenge and does not hard-stop.
    if app.get("captcha_interactive"):
        hard_stops.append("captcha_present")
    for f in fields:
        if (f.get("type") in EEO_TYPES and f.get("required")
                and not f.get("has_decline_option", False)):
            hard_stops.append("eeo_required_no_decline")
            break
    sal = app.get("required_salary_number")
    if cfg.comp_floor and isinstance(sal, (int, float)) and sal < cfg.comp_floor:
        hard_stops.append("required_salary_below_floor")

    # ---- SOFT GATES --------------------------------------------------------
    on_list = bool(app.get("on_target_list"))
    fit = app.get("fit_score")
    fit_ok = (isinstance(fit, (int, float)) and fit >= cfg.fit_threshold
              and app.get("fit_decision") == "auto_stage")
    if not (on_list or fit_ok):
        failures.append("target_list")
    if not fit_ok:
        failures.append("fit_threshold")

    checked = _parse_iso(app.get("live_checked_at"))
    age_h = (now - checked).total_seconds() / 3600 if checked else None
    if age_h is None or age_h > cfg.liveness_max_age_hours or age_h < 0:
        failures.append("live")

    resume = app.get("resume") or {}
    if (resume.get("tailored") or resume.get("pdf_stale")
            or not cfg.standing_pdf or resume.get("pdf_path") != cfg.standing_pdf):
        failures.append("resume_standing")

    if not fields or not all(_field_covered(f) for f in fields):
        failures.append("full_bank_coverage")

    if any(f.get("requires_personalization")
           and not f.get("personalization_verified") for f in fields):
        failures.append("no_personalization_debt")

    if any(_is_open_gate(f) for f in fields):
        failures.append("no_open_gates")

    if any(f.get("type") in FREETEXT_TYPES and f.get("confidence") != VERIFIED
           for f in fields):
        failures.append("no_novel_freetext")

    if daily_count >= cfg.daily_cap or company_count >= cfg.per_company_cap:
        failures.append("volume_cap")

    rank = app.get("rank")
    if not isinstance(rank, int) or rank < 1 or rank > cfg.auto_submit_top_n:
        failures.append("top_n_rank")

    assert set(failures) <= SOFT_GATE_IDS, set(failures) - SOFT_GATE_IDS
    assert set(hard_stops) <= HARD_STOP_IDS, set(hard_stops) - HARD_STOP_IDS

    eligible = not failures and not hard_stops
    return GateResult(
        eligible=eligible,
        decision="auto_submit" if eligible else "review",
        failures=sorted(set(failures)),
        hard_stops=sorted(set(hard_stops)),
    )


def load_gate_config(profile_path: str = "") -> GateConfig:
    """Load GateConfig from config/profile.yml (or a given path). Falls back to
    fail-closed DEFAULTS if the file or a YAML parser is unavailable."""
    import os
    if not profile_path:
        here = os.path.dirname(os.path.abspath(__file__))
        profile_path = os.path.join(here, "..", "config", "profile.yml")
    try:
        import yaml  # type: ignore
        with open(profile_path, encoding="utf-8") as fh:
            return GateConfig.from_profile(yaml.safe_load(fh) or {})
    except Exception:
        return DEFAULTS


if __name__ == "__main__":
    import json, sys
    if len(sys.argv) != 2:
        print("usage: gate.py <application.json>")
        sys.exit(2)
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        application = json.load(fh)
    r = evaluate(application, config=load_gate_config())
    print(json.dumps({
        "eligible": r.eligible, "decision": r.decision,
        "failures": r.failures, "hard_stops": r.hard_stops,
    }, indent=2))
    sys.exit(0 if r.eligible else 1)
