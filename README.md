# job-search-autopilot

An open pipeline for running a disciplined, mostly-hands-off job search:
**discover → dedup → liveness-check → evidence-score → pre-fill → gate →
(optionally) auto-submit → hiring-manager outreach → learn**. It works for any
role type, not just product — you define your own role families and evidence.

Two ways to run it:

- **Python core (standalone):** a deterministic, pure-stdlib library and CLI.
  It dedups, checks links, applies the scoring math, and enforces the
  auto-submit gate. It ends at a *staged, pre-filled queue* — submission itself
  needs a browser, so standalone mode stops there and hands you the queue.
- **Claude skill (full loop):** the same core plus prompt files that let Claude
  (Code or Cowork) read live forms, fill them, submit through the browser, find
  the hiring manager, and draft outreach. This is the complete product.

## Safety, up front

Auto-submit is **on by default**. The safety mechanism is not an off switch —
it is the gate: it **fails closed** (anything missing or unknown drops to manual
review), caps volume (default 5/day, 2/company), and hard-stops on cover
letters, assessments, logins, captchas, referrals, and below-floor salary. See
[`docs/AUTO_SUBMIT.md`](docs/AUTO_SUBMIT.md) once it ships. Some ATS terms of
service restrict automated submission; that choice is yours to own.

Nothing personal is hard-coded. Every fact about you lives in `config/` and
`data/` templates that you fill in. A privacy scrub
([`scripts/privacy_scan.py`](scripts/privacy_scan.py)) runs on every commit and
in CI so your data never ends up in a fork.

## Status

Core is in progress: `store.py`, `gate.py`, `check_liveness.py`, `fit_score.py`,
`reconcile.py`, and `calibration.py` with tests, plus the config templates.
Discovery, digest, outreach, and the full docs land in later phases. See the
build plan.

The outcome loop is closed end to end in the core: `reconcile.py` records each
submitted application's real outcome (interview / offer / rejected) from
recruiting mail, and `calibration.py` turns those outcomes into
`data/calibration.md` — a short appendix the scorer reads so tomorrow's fit
scores learn from what actually happened. Run it with `autopilot calibrate`
(or `--dry-run`). It stays silent until at least three real outcomes exist.

The first skill prompt, [`skill/prompts/fit_scoring.md`](skill/prompts/fit_scoring.md),
is now present: it produces the anchored 0–4 ratings and cited evidence that
`fit_score.py` turns into a score and routing decision. It is fully
config-driven (role families from `config/scoring.yml`, proof from
`data/evidence.json`) and reads the optional `data/calibration.md` appendix as
advisory tie-break context only. A spec-sync test binds the prompt's documented
output to the scorer's contract so the two can't drift.

## Quickstart (core)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python3 tools/cli.py init          # copies config/data templates into place
pytest -q                          # deterministic core + privacy scrub
```

## License

MIT. See [LICENSE](LICENSE).
