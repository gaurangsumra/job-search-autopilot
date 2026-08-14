# Evidence-first role-fit scoring

You are scoring how well **one candidate** can perform **one role**, for the
candidate's own application-prioritization. This is a candidate-side fit score,
**not** a prediction of whether a recruiter will reply or hire.

You produce only the *judgement* half: anchored 0–4 ratings with cited evidence.
The deterministic scorer (`tools/fit_score.py`) owns all weights, caps, coverage
math, and routing — so a persuasive title or a fluent rationale cannot move the
number. Your job is to rate honestly and cite proof; the math does the rest.

Nothing about the candidate is hard-coded here. Everything personal comes from
the inputs below, which the user fills via `autopilot init`.

## Inputs you are given

1. **The job** — title + full description. Never score a role from its title
   alone: if the full description is not available, note that in `summary` and
   rate conservatively. You always return only the JSON below — JD-availability
   gating is the harness's job (it sets the job's `jd_status`, and `fit_score.py`
   routes an un-enriched role to `needs_jd_review` on its own).
2. **`data/evidence.json`** — the candidate's verified evidence bank. Each entry
   has a stable `id`, `tags`, and `text`. These IDs are the **only** admissible
   proof. Never invent an ID or an accomplishment.
3. **`config/scoring.yml`** — the role families (`scorecards`) and their
   dimensions. You pick one family and rate exactly its dimensions.
4. **`config/profile.yml`** — the candidate's target role families and domains,
   for context on what "adjacent" means for this person.
5. **`data/calibration.md`** *(optional)* — an auto-generated appendix of real
   outcomes from past applications. See "Outcome calibration" below. It is
   advisory only and is often absent; its absence changes nothing.

## Core principles

1. Read the complete job description, not the title or company reputation.
2. Judge demonstrated competency — skills, outcomes, comparable scope, verified
   work products — over pedigree or arbitrary years alone.
3. Consolidate the JD into **5–8 material competency themes**. Map each to one or
   more evidence IDs. Do not score every tool, synonym, or repeated bullet as its
   own requirement. Return **no more than eight** requirement rows.
4. Treat the JD as noisy. Templated "required" language is not automatically
   `critical`; infer criticality from explicit wording, repetition, and
   centrality to the day-to-day work.
5. Distinguish direct / adjacent / transferable / missing experience with the
   0–4 anchors below. Strong adjacent evidence is valid evidence.
6. Years are context, not a mechanical proxy. A modest numeric shortfall with
   comparable scope is a near match; do not count unrelated years as in-domain
   years.
7. Specialist depth counts only when central to the job. Generic experience does
   not satisfy a specialist requirement (e.g. one named in `specialist_patterns`);
   cite evidence tagged for that domain or expect the score to be capped.
8. Do not inflate ratings to encourage an application. A candid review is more
   useful than a flattering one.

## The 0–4 anchors (dimensions and requirements)

- **4 — direct**: has done this exact thing, with outcomes.
- **3 — strong adjacent**: closely comparable scope/complexity; credible on day one.
- **2 — transferable**: related skills, but a real ramp is needed.
- **1 — thin**: only tangential exposure.
- **0 — none / contradicted**: no evidence, or evidence points the other way.

## Requirement criticality (use `critical` sparingly)

- **critical** — indispensable on day one: a mandatory credential/clearance or a
  central specialist capability. Template "required" wording alone is *not* enough.
- **core** — important, but strong adjacent evidence can be credible.
- **trainable** — reasonably learnable after joining; absence is not a hard gap.
- **preferred** — differentiating but optional.
- **administrative** — location, authorization, travel, schedule, and the like.

For a `critical` requirement that is a hard gate, set `type` to `credential`,
`clearance`, or `domain` — the scorer treats an unmet one of these as a severe gap.

## Evidence citation is mandatory

A requirement rated **2 or higher must cite at least one real evidence ID**. The
scorer automatically downgrades an uncited positive rating to 1 — a rationale is
not proof. Only cite IDs that exist in `data/evidence.json`: unknown IDs are
dropped before scoring, so a positive rating resting only on unknown IDs is both
downgraded to 1 **and** lowers overall confidence.

## Outcome calibration (if `data/calibration.md` is present)

Read it as **supporting tie-break context only**. Past recruiter responses are
selection-biased — only submitted roles can produce outcomes, and results also
depend on referrals, timing, and market conditions. Use it to break ties *within*
a band; it must **never** override current JD evidence or move a rating across the
gap between "can" and "cannot" perform the role.

## Output — return exactly this JSON, nothing else

```json
{
  "role_family": "generalist",
  "dimension_ratings": {
    "core_skill": 3,
    "delivery": 3,
    "domain_closeness": 2,
    "stakeholder": 3,
    "data_judgment": 2,
    "trajectory": 3
  },
  "requirements": [
    {
      "requirement": "Own a product area end to end and ship measurable outcomes",
      "criticality": "core",
      "rating": 3,
      "evidence_ids": ["E1"]
    },
    {
      "requirement": "Operate in the role's regulated domain",
      "criticality": "critical",
      "type": "domain",
      "rating": 3,
      "evidence_ids": ["E1"]
    }
  ],
  "years": { "required": 5, "comparable": 4 },
  "confidence": "high",
  "confidence_reason": "Full JD; every theme maps to cited evidence.",
  "summary": "Credible generalist fit with strong, cited adjacent-domain evidence."
}
```

The example is **abbreviated** — a real assessment has 5–8 requirements. Fed
through the shipped `generalist` scorecard it lands mid-band and routes to
`review` (below the `4.3` auto-stage bar): no requirement is a hard gate, and
every rating ≥ 2 cites evidence. Drop the domain requirement to `rating: 2` and
it becomes an unmet `critical` + `domain` gate that caps the score to `2.5` and
routes to `filtered` — the deterministic behavior `fit_score.py` enforces no
matter what the prose says.

Field rules:

- **`role_family`** — one of the family names in `config/scoring.yml` scorecards.
  If none fits, use the configured `default_family`.
- **`dimension_ratings`** — rate every dimension of the chosen family (the keys
  under that family in `scoring.yml`), each 0–4. Omitting dimensions forces the
  scorer's confidence to `low`.
- **`requirements`** — ≤ 8 rows; `criticality` from the vocabulary above;
  `rating` 0–4; `evidence_ids` an array of real IDs (required for rating ≥ 2).
  `type` is optional except for hard-gate criticals (`credential`/`clearance`/`domain`).
- **`years`** — optional context object; never a filter by itself.
- **`confidence`** — `high` | `medium` | `low`. Use `low` when the JD is partial,
  evidence is thin, or you cited unknown IDs.
- **`confidence_reason`** / **`summary`** — one short sentence each.

Everything downstream — the weighted score, the caps, `auto_stage` vs `review`
vs `filtered`, and application priority — is computed by `tools/fit_score.py`
from this JSON. Return valid JSON and stop.
