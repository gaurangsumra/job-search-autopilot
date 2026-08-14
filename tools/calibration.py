#!/usr/bin/env python3
"""
calibration.py — turn real application outcomes into a scoring feedback appendix.

This is the reinforcing half of the loop. reconcile.py records each submitted
application's real outcome (interview | offer | rejected) from recruiting mail;
this module turns those outcomes into data/calibration.md — a short "here is what
actually happened" appendix the scorer reads alongside its rubric, so tomorrow's
fit scores learn from real signal instead of re-guessing in a vacuum.

Where it plugs in:
  - Skill mode: the fit-scoring prompt includes calibration.md when present.
  - CLI-standalone: paste calibration.md above the rubric when you score by hand,
    or have your scoring harness read it.

Deliberately conservative: emits nothing until at least MIN_SIGNALS real outcomes
exist — an appendix built on one or two data points is noise, not signal. What it
emits is advisory tie-break calibration only; the rubric's hard rules (seniority
ceiling, function fit, location, specialist-domain caps) always win. Pure stdlib.

Usage:
    calibration.py                 # write data/calibration.md (if enough signal)
    calibration.py --dry-run       # report counts, write nothing
    calibration.py --min-signals N # override the emit threshold
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

DEFAULT_OUT = os.path.join(_HERE, "..", "data", "calibration.md")
MIN_SIGNALS = 3

# Which recorded outcomes count as positive vs negative signal. Kept in sync with
# reconcile.py's outcome vocabulary (interview | offer | rejected).
POSITIVE_OUTCOMES = ("interview", "offer")
NEGATIVE_OUTCOMES = ("rejected",)


def _verb(n: int, singular: str, plural: str) -> str:
    """Subject-verb agreement for the generated (model-facing) prose."""
    return singular if n == 1 else plural


def summarize(rows) -> dict:
    """Partition submitted-application rows by real outcome. Pure; no I/O.

    `rows` are mappings with at least: company, role, fit_score, outcome.

    Anything that is not a known positive/negative outcome (None, "", or an
    out-of-vocabulary value someone set by hand) falls into `pending` as the
    residual, so the three buckets always sum to `submitted` and the counts line
    can never silently understate.
    """
    interviews = [r for r in rows if r["outcome"] in POSITIVE_OUTCOMES]
    rejections = [r for r in rows if r["outcome"] in NEGATIVE_OUTCOMES]
    pending = [r for r in rows
               if r["outcome"] not in POSITIVE_OUTCOMES
               and r["outcome"] not in NEGATIVE_OUTCOMES]
    return {
        "submitted": len(rows),
        "interviews": interviews,
        "rejections": rejections,
        "pending": pending,
        "signals": len(interviews) + len(rejections),
    }


def _fmt(row) -> str:
    fit = f"{row['fit_score']:.1f}" if row["fit_score"] is not None else "?"
    return f"- {row['company']} — {row['role']} (scored {fit})"


def build_appendix(rows, *, today: str, min_signals: int = MIN_SIGNALS) -> "str | None":
    """Return the calibration markdown for submitted-app `rows`, or None when
    there are fewer than `min_signals` real outcomes.

    Pure: same inputs -> same string. No clock and no files (the caller supplies
    `today`), so this is the unit-testable core — mirrors reconcile.reconcile().
    """
    s = summarize(rows)
    if s["signals"] < min_signals:
        return None
    interviews, rejections, pending = s["interviews"], s["rejections"], s["pending"]
    lines = [
        f"## Live calibration from real outcomes (auto-generated {today} — do not hand-edit)",
        "",
        f"Of {s['submitted']} submitted applications: {len(interviews)} produced "
        f"interviews/offers, {len(rejections)} {_verb(len(rejections), 'was', 'were')} "
        f"rejected, {len(pending)} {_verb(len(pending), 'has', 'have')} no response yet.",
        "",
    ]
    if interviews:
        lines += [
            "POSITIVE SIGNAL — these produced interviews. Score roles resembling "
            "them (domain, title, comp band, company type) toward the top of their "
            "band:",
        ] + [_fmt(r) for r in interviews] + [""]
    if rejections:
        lines += [
            "NEGATIVE SIGNAL — these were rejected. If a pattern dominates this "
            "list, be more skeptical of that pattern (bottom of band, not below):",
        ] + [_fmt(r) for r in rejections] + [""]
    lines += [
        "Use this ONLY as tie-break calibration within the rubric's bands — the "
        "hard rules (seniority ceiling, function fit, location, specialist-domain "
        "caps) always win.",
    ]
    return "\n".join(lines) + "\n"


def _submitted_rows(store):
    """Submitted applications, oldest first — the population calibration reads."""
    # `id` breaks ties: mark_submitted stamps submitted_at at seconds precision
    # and reconcile confirms a batch in one pass, so many rows share a timestamp.
    # Without the tiebreaker SQLite could order bullets differently across runs.
    return store.conn.execute(
        "SELECT company, role, fit_score, outcome FROM applications "
        "WHERE status = 'submitted' ORDER BY submitted_at, id").fetchall()


def write_appendix(store, out_path: str = DEFAULT_OUT, *,
                   min_signals: int = MIN_SIGNALS, today: str | None = None,
                   apply: bool = True) -> dict:
    """Read submitted applications from `store` and, when enough real outcomes
    exist, write the calibration appendix to `out_path`. Returns a summary dict.

    With apply=False nothing is written — a dry run that still reports counts.
    """
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = _submitted_rows(store)
    s = summarize(rows)
    appendix = build_appendix(rows, today=today, min_signals=min_signals)
    written = False
    if appendix is not None and apply:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(appendix)
        written = True
    return {
        "submitted": s["submitted"],
        "interviews": len(s["interviews"]),
        "rejections": len(s["rejections"]),
        "pending": len(s["pending"]),
        "signals": s["signals"],
        "min_signals": min_signals,
        "emitted": appendix is not None,
        "written": written,
        "out_path": out_path,
    }


def main(argv=None) -> int:
    import argparse
    from store import Store
    p = argparse.ArgumentParser(
        prog="calibration",
        description="Write data/calibration.md from real application outcomes.")
    p.add_argument("--dry-run", action="store_true",
                   help="report counts without writing the file")
    p.add_argument("--min-signals", type=int, default=MIN_SIGNALS,
                   help=f"minimum real outcomes before emitting (default {MIN_SIGNALS})")
    p.add_argument("--out", default=DEFAULT_OUT, help="output path for the appendix")
    args = p.parse_args(argv)
    with Store() as st:
        r = write_appendix(st, args.out, min_signals=args.min_signals,
                           apply=not args.dry_run)
    if not r["emitted"]:
        print(f"calibration: only {r['signals']} real outcome(s) so far "
              f"(need {r['min_signals']}) — not emitting an appendix yet")
    else:
        verb = "would write" if args.dry_run else "wrote"
        print(f"calibration: {verb} {r['out_path']} "
              f"({r['interviews']} interview / {r['rejections']} reject signals)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
