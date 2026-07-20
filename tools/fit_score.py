#!/usr/bin/env python3
"""
fit_score.py — the DETERMINISTIC half of fit scoring.

The split, unchanged from the source system: a model rates anchored evidence
(role_family choice, 0-4 dimension ratings, and per-requirement ratings with
cited evidence IDs); THIS module owns the weights, caps, coverage math, and
routing. That prevents a persuasive title or narrative from overriding a missing
critical skill, an above-band scope signal, or an unavailable job description.

Two ways to get the model ratings:
  - Skill mode: Claude produces them per skill/prompts/fit_scoring.md.
  - CLI-standalone: you paste the JD + rubric into any model and feed the JSON
    array back, or use the optional ANTHROPIC_API_KEY harness. Either way, the
    ratings arrive as a dict and `apply_assessment` does the rest.

Nothing here is role-specific. Scorecards, specialist-domain patterns, and the
routing thresholds all come from ScoringConfig (config/scoring.yml). Pure stdlib.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as dc_field
from datetime import datetime, timezone

CRITICALITIES = {"critical", "core", "trainable", "preferred", "administrative"}


@dataclass(frozen=True)
class ScoringConfig:
    """Everything the routing math personalizes on. Load from scoring.yml.

    scorecards:        {family_name: {dimension: weight, ...}, ...} weights sum ~100.
    specialist_patterns: {domain: [regex, ...]} — domains that need matching
                         evidence tags or the score is capped.
    """
    scorecards: dict = dc_field(default_factory=dict)
    specialist_patterns: dict = dc_field(default_factory=dict)
    default_family: str = "general"
    fit_min: float = 4.3
    review_min: float = 3.3
    coverage_floor: float = 85.0
    raw_multiplier: float = 1.25       # scales weighted 0-4 ratings to a 0-5 score
    severe_gap_cap: float = 2.5        # missing critical credential/clearance/domain
    critical_gap_cap: float = 3.2      # unsupported critical requirement
    specialist_cap: float = 3.2        # specialist domain lacks matching evidence
    seniority_cap: float = 2.5         # JD body requests a higher band than the title
    model_version: str = "fit-score-v1"
    # Seniority bands that, if requested in the JD body, cap a lower-titled role.
    seniority_bands: tuple = ("principal", "staff", "director", "group")

    @classmethod
    def from_config(cls, cfg: dict) -> "ScoringConfig":
        cfg = cfg or {}
        thr = cfg.get("thresholds") or {}
        caps = cfg.get("caps") or {}
        return cls(
            scorecards=cfg.get("scorecards") or {},
            specialist_patterns=cfg.get("specialist_patterns") or {},
            default_family=cfg.get("default_family", cls.default_family),
            fit_min=float(thr.get("fit_min", cls.fit_min)),
            review_min=float(thr.get("review_min", cls.review_min)),
            coverage_floor=float(thr.get("coverage_floor", cls.coverage_floor)),
            raw_multiplier=float(cfg.get("raw_multiplier", cls.raw_multiplier)),
            severe_gap_cap=float(caps.get("severe_gap", cls.severe_gap_cap)),
            critical_gap_cap=float(caps.get("critical_gap", cls.critical_gap_cap)),
            specialist_cap=float(caps.get("specialist", cls.specialist_cap)),
            seniority_cap=float(caps.get("seniority", cls.seniority_cap)),
            model_version=cfg.get("model_version", cls.model_version),
            seniority_bands=tuple(cfg.get("seniority_bands", cls.seniority_bands)),
        )


def _bounded_rating(value) -> int:
    try:
        return max(0, min(4, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _evidence_index(candidate_evidence: dict):
    rows = candidate_evidence.get("evidence") if isinstance(candidate_evidence, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("candidate evidence bank is missing or empty")
    by_id = {str(r["id"]): r for r in rows if isinstance(r, dict) and r.get("id")}
    return by_id, set(by_id)


def detect_specialist_domains(job: dict, cfg: ScoringConfig) -> list:
    text = " ".join([job.get("title") or "", job.get("description") or ""]).lower()
    title = (job.get("title") or "").lower()
    found = []
    for domain, patterns in (cfg.specialist_patterns or {}).items():
        matches = sum(bool(re.search(p, text, re.I)) for p in patterns)
        title_match = any(re.search(p, title, re.I) for p in patterns)
        if matches >= 2 or title_match:
            found.append(domain)
    return found


def _body_seniority_conflict(job: dict, cfg: ScoringConfig):
    title = (job.get("title") or "").lower()
    bands = "|".join(re.escape(b) for b in cfg.seniority_bands)
    if re.search(r"\b(" + bands + r"|head of|group product manager)\b", title):
        return None  # explicit title seniority is owned by discovery/title rules
    desc = job.get("description") or ""
    m = re.search(
        r"(?:looking for|seeking|as)\s+(?:a\s+|an\s+)?(?:seasoned\s+)?"
        r"(" + bands + r")\s+(?:product|program|manager|lead|role)", desc, re.I)
    return m.group(1).lower() if m else None


def _application_priority(job, fit_score, decision, candidate_evidence):
    """Rank application value separately from competency fit. Company preference
    and disclosed compensation can reorder similar roles; neither erases a gap."""
    prefs = candidate_evidence.get("application_preferences") or {}
    score = float(fit_score) * 20
    reasons = ["competency fit %.1f/5" % fit_score]
    company = (job.get("companyName") or "").strip().lower()
    targets = {str(x).strip().lower() for x in prefs.get("target_companies") or []}
    if company and company in targets:
        score += 5
        reasons.append("target company")
    salary_max = job.get("salaryMax")
    salary_min = job.get("salaryMin")
    target_comp = prefs.get("target_compensation")
    minimum_comp = prefs.get("minimum_compensation")
    if isinstance(salary_max, (int, float)) and isinstance(target_comp, (int, float)) \
            and salary_max >= target_comp:
        score += 5
        reasons.append("disclosed range reaches target compensation")
    elif isinstance(salary_max, (int, float)) and isinstance(minimum_comp, (int, float)) \
            and salary_max < minimum_comp:
        score -= 10
        reasons.append("disclosed range is below compensation floor")
    elif isinstance(salary_min, (int, float)) and isinstance(target_comp, (int, float)) \
            and salary_min >= target_comp:
        score += 5
        reasons.append("disclosed range starts at target compensation")
    if decision == "review":
        score = min(score, 79)
    elif decision in {"filtered", "needs_jd_review"}:
        score = min(score, 39)
    score = int(round(max(0, min(100, score))))
    label = "high" if score >= 80 else "medium" if score >= 60 else "low"
    return score, label, reasons


def apply_assessment(job: dict, assessment: dict, candidate_evidence: dict,
                     cfg: ScoringConfig) -> dict:
    """Validate model evidence, calculate score, apply caps, and route the role.

    `assessment` is the model's output for one role: role_family,
    dimension_ratings, requirements[], years, confidence. Returns `job` updated
    with fit_score / fit_decision / fit_confidence / fit_audit."""
    result = dict(job)
    evidence_by_id, valid_ids = _evidence_index(candidate_evidence)
    scorecards = cfg.scorecards or {}
    family = assessment.get("role_family")
    if family not in scorecards:
        family = cfg.default_family if cfg.default_family in scorecards \
            else (next(iter(scorecards), None))
    if family is None:
        raise ValueError("no scorecards configured; set scorecards in scoring.yml")
    scorecard = scorecards[family]
    supplied = assessment.get("dimension_ratings") or {}
    dimensions = {name: _bounded_rating(supplied.get(name)) for name in scorecard}
    missing_dimensions = [name for name in scorecard if name not in supplied]
    raw_score = round(
        (sum(dimensions[n] * w for n, w in scorecard.items()) / 100) * cfg.raw_multiplier, 2)

    requirements = []
    invalid_evidence = []
    coverage_num = coverage_den = 0.0
    critical_gaps = []
    severe_gaps = []
    cited_ids = set()
    for raw in assessment.get("requirements") or []:
        if not isinstance(raw, dict) or not raw.get("requirement"):
            continue
        req = dict(raw)
        req["criticality"] = req.get("criticality") if req.get("criticality") in CRITICALITIES else "core"
        ids = [str(x) for x in (req.get("evidence_ids") or [])]
        invalid_evidence.extend([x for x in ids if x not in valid_ids])
        ids = [x for x in ids if x in valid_ids]
        cited_ids.update(ids)
        rating = _bounded_rating(req.get("rating"))
        # A positive competency claim with no source evidence is transferable at
        # best; this blocks model-written rationales from becoming proof.
        if rating >= 2 and not ids:
            rating = 1
        req["rating"] = rating
        req["evidence_ids"] = ids
        if req["criticality"] in {"critical", "core"}:
            weight = 2.0 if req["criticality"] == "critical" else 1.0
            coverage_den += 4.0 * weight
            coverage_num += rating * weight
        if req["criticality"] == "critical" and rating < 3:
            critical_gaps.append(req["requirement"])
            if req.get("type") in {"credential", "clearance", "domain"}:
                severe_gaps.append(req["requirement"])
        requirements.append(req)
    coverage = round(100 * coverage_num / coverage_den, 1) if coverage_den else 0.0

    specialist_domains = detect_specialist_domains(result, cfg)
    cited_tags = {tag for eid in cited_ids
                  for tag in (evidence_by_id[eid].get("tags") or [])}
    specialist_gaps = [d for d in specialist_domains if d not in cited_tags]
    seniority_conflict = _body_seniority_conflict(result, cfg)

    confidence = assessment.get("confidence")
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
    if missing_dimensions or invalid_evidence or not requirements:
        confidence = "low"

    caps = []
    score = raw_score
    if severe_gaps:
        score = min(score, cfg.severe_gap_cap)
        caps.append("missing critical credential/clearance/specialist domain")
    elif critical_gaps:
        score = min(score, cfg.critical_gap_cap)
        caps.append("unsupported critical requirement")
    if specialist_gaps:
        score = min(score, cfg.specialist_cap)
        caps.append("specialist domain lacks matching evidence")
    if seniority_conflict:
        score = min(score, cfg.seniority_cap)
        caps.append("JD body requests %s-level scope" % seniority_conflict)
    if result.get("jd_status") != "enriched":
        score = 0.0
        caps.append("full JD unavailable")
    score = round(score, 1)

    if result.get("jd_status") != "enriched":
        decision = "needs_jd_review"
    elif (score >= cfg.fit_min and confidence == "high" and coverage >= cfg.coverage_floor
          and not critical_gaps and not specialist_gaps and not seniority_conflict):
        decision = "auto_stage"
    elif score >= cfg.review_min:
        decision = "review"
    else:
        decision = "filtered"

    priority_score, priority, priority_reasons = _application_priority(
        result, score, decision, candidate_evidence)

    summary = (assessment.get("summary") or "Structured assessment completed.").strip()
    if caps:
        summary += " Caps: " + "; ".join(dict.fromkeys(caps)) + "."
    audit = {
        "model_version": cfg.model_version,
        "profile_version": candidate_evidence.get("profile_version"),
        "role_family": family,
        "dimension_ratings": dimensions,
        "dimension_weights": scorecard,
        "raw_score": raw_score,
        "required_coverage_pct": coverage,
        "requirements": requirements,
        "years": assessment.get("years") or {},
        "critical_gaps": critical_gaps,
        "specialist_domains": specialist_domains,
        "specialist_gaps": specialist_gaps,
        "seniority_conflict": seniority_conflict,
        "invalid_evidence_ids": sorted(set(invalid_evidence)),
        "missing_dimensions": missing_dimensions,
        "caps": list(dict.fromkeys(caps)),
        "confidence_reason": assessment.get("confidence_reason") or "",
        "application_priority_score": priority_score,
        "application_priority": priority,
        "application_priority_reasons": priority_reasons,
    }
    result.update({
        "fit_score": score,
        "fit_reason": summary,
        "fit_decision": decision,
        "fit_confidence": confidence,
        "fit_audit": audit,
        "fit_model_version": cfg.model_version,
        "profile_version": candidate_evidence.get("profile_version"),
        "specialist_domains": specialist_domains,
        "application_priority_score": priority_score,
        "application_priority": priority,
    })
    return result


def mark_unassessable(job: dict, reason: str, cfg: ScoringConfig) -> dict:
    result = dict(job)
    result.update({
        "fit_score": 0.0, "fit_reason": reason, "fit_decision": "needs_jd_review",
        "fit_confidence": "low", "fit_model_version": cfg.model_version,
        "application_priority_score": 0, "application_priority": "low",
        "fit_audit": {"model_version": cfg.model_version, "error": reason},
    })
    return result


def load_scoring_config(path: str = "") -> ScoringConfig:
    import os
    if not path:
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, "..", "config", "scoring.yml")
    try:
        import yaml  # type: ignore
        with open(path, encoding="utf-8") as fh:
            return ScoringConfig.from_config(yaml.safe_load(fh) or {})
    except Exception:
        return ScoringConfig()
