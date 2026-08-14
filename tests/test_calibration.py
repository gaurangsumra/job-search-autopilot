#!/usr/bin/env python3
"""
calibration tests — the reinforcing half of the loop. Uses an in-memory store
and fake companies (no personal data). Proves: nothing is emitted below the
signal threshold, only submitted rows with real outcomes count, the appendix is
deterministic for fixed inputs, and dry-run writes nothing.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from store import Store  # noqa: E402
import calibration as C  # noqa: E402


def _store():
    return Store(":memory:").connect()


def _submit(store, company, role, url, *, fit_score=None, outcome=None):
    """Record an application, confirm it, and optionally attach an outcome."""
    aid = store.record_application(company, role, url, fit_score=fit_score)
    store.mark_submitted(aid)
    if outcome is not None:
        store.record_outcome(aid, outcome, note="test")
    return aid


def test_below_threshold_emits_nothing():
    s = _store()
    _submit(s, "Acme", "Product Manager", "https://acme/1", fit_score=4.4, outcome="interview")
    _submit(s, "Globex", "PM Cloud", "https://g/1", fit_score=3.9, outcome="rejected")
    # only 2 real signals; default MIN_SIGNALS is 3
    r = C.write_appendix(s, today="2026-08-13")
    assert r["signals"] == 2
    assert r["emitted"] is False and r["written"] is False


def test_appendix_emitted_with_enough_signal():
    s = _store()
    _submit(s, "Acme", "Product Manager", "https://acme/1", fit_score=4.5, outcome="interview")
    _submit(s, "Initech", "Growth PM", "https://i/1", fit_score=4.2, outcome="offer")
    _submit(s, "Globex", "PM Cloud", "https://g/1", fit_score=3.8, outcome="rejected")
    _submit(s, "Umbrella", "PM Ads", "https://u/1", fit_score=4.0)  # pending, no outcome
    md = C.build_appendix(
        list(C._submitted_rows(s)), today="2026-08-13", min_signals=3)
    assert md is not None
    assert "POSITIVE SIGNAL" in md and "NEGATIVE SIGNAL" in md
    assert "Acme — Product Manager (scored 4.5)" in md
    assert "Initech — Growth PM (scored 4.2)" in md      # offer counts as positive
    assert "Globex — PM Cloud (scored 3.8)" in md
    # counts line: 4 submitted, 2 interviews/offers, 1 rejected, 1 pending. Assert
    # on the numeric fragments, not the full clause, so grammar tweaks don't break it.
    assert "Of 4 submitted applications" in md
    assert "2 produced interviews/offers" in md
    assert "1 was rejected" in md and "1 has no response yet" in md   # singular agreement


def test_counts_pluralize_correctly():
    s = _store()
    _submit(s, "Acme", "PM", "https://acme/1", outcome="interview")
    _submit(s, "Beta", "PM", "https://b/1", outcome="interview")
    _submit(s, "Globex", "PM", "https://g/1", outcome="rejected")
    _submit(s, "Delta", "PM", "https://d/1", outcome="rejected")
    _submit(s, "Umbrella", "PM", "https://u/1")   # pending
    _submit(s, "Wonka", "PM", "https://w/1")      # pending
    md = C.build_appendix(list(C._submitted_rows(s)), today="2026-08-13", min_signals=3)
    assert "2 were rejected" in md and "2 have no response yet" in md   # plural agreement


def test_out_of_vocab_outcome_counts_as_pending():
    s = _store()
    # someone hand-sets an outcome outside the known vocabulary
    a = _submit(s, "Acme", "PM", "https://acme/1")
    s.record_outcome(a, "withdrawn", note="candidate withdrew")
    _submit(s, "Beta", "PM", "https://b/1", outcome="interview")
    _submit(s, "Globex", "PM", "https://g/1", outcome="rejected")
    _submit(s, "Delta", "PM", "https://d/1", outcome="rejected")
    r = C.write_appendix(s, today="2026-08-13", apply=False)
    # buckets must sum to submitted: unknown 'withdrawn' falls into pending, not lost
    assert r["submitted"] == 4
    assert r["interviews"] + r["rejections"] + r["pending"] == r["submitted"]
    assert r["pending"] == 1 and r["signals"] == 3


def test_null_fit_score_renders_question_mark():
    s = _store()
    _submit(s, "Acme", "PM", "https://acme/1", fit_score=None, outcome="interview")
    _submit(s, "Globex", "PM", "https://g/1", fit_score=4.1, outcome="rejected")
    _submit(s, "Initech", "PM", "https://i/1", fit_score=3.7, outcome="rejected")
    md = C.build_appendix(list(C._submitted_rows(s)), today="2026-08-13", min_signals=3)
    assert "Acme — PM (scored ?)" in md


def test_only_submitted_rows_count():
    s = _store()
    # a staged (never submitted) row must not appear even if it somehow has an outcome
    staged = s.record_application("Hooli", "PM", "https://h/1", fit_score=5.0)
    s.record_outcome(staged, "interview", note="stray")
    _submit(s, "Acme", "PM A", "https://acme/1", outcome="interview")
    _submit(s, "Acme2", "PM B", "https://acme/2", outcome="interview")
    _submit(s, "Acme3", "PM C", "https://acme/3", outcome="rejected")
    r = C.write_appendix(s, today="2026-08-13", apply=False)
    assert r["submitted"] == 3            # Hooli excluded (staged)
    assert r["signals"] == 3 and r["emitted"] is True


def test_deterministic_for_fixed_inputs():
    s = _store()
    _submit(s, "Acme", "PM", "https://acme/1", fit_score=4.4, outcome="interview")
    _submit(s, "Globex", "PM", "https://g/1", fit_score=4.1, outcome="rejected")
    _submit(s, "Initech", "PM", "https://i/1", fit_score=3.7, outcome="rejected")
    rows = list(C._submitted_rows(s))
    a = C.build_appendix(rows, today="2026-08-13", min_signals=3)
    b = C.build_appendix(rows, today="2026-08-13", min_signals=3)
    assert a == b and a is not None


def test_dry_run_writes_nothing(tmp_path):
    s = _store()
    _submit(s, "Acme", "PM", "https://acme/1", outcome="interview")
    _submit(s, "Globex", "PM", "https://g/1", outcome="rejected")
    _submit(s, "Initech", "PM", "https://i/1", outcome="rejected")
    out = tmp_path / "calibration.md"
    r = C.write_appendix(s, str(out), today="2026-08-13", apply=False)
    assert r["emitted"] is True          # would emit
    assert r["written"] is False
    assert not out.exists()              # but wrote nothing


def test_apply_writes_file(tmp_path):
    s = _store()
    _submit(s, "Acme", "PM", "https://acme/1", fit_score=4.4, outcome="interview")
    _submit(s, "Globex", "PM", "https://g/1", fit_score=4.1, outcome="rejected")
    _submit(s, "Initech", "PM", "https://i/1", fit_score=3.7, outcome="rejected")
    out = tmp_path / "sub" / "calibration.md"   # parent created on demand
    r = C.write_appendix(s, str(out), today="2026-08-13")
    assert r["written"] is True and out.exists()
    assert "Live calibration from real outcomes" in out.read_text()


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
