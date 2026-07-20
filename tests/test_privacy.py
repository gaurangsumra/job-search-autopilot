#!/usr/bin/env python3
"""
Privacy scrub as a test. Proves (1) the scanner catches the leak categories it
must, (2) example/test domains are allowed so fixtures keep working, and (3) the
committed source tree has zero STRUCTURAL PII (real emails, phones, comp
figures). The user denylist is intentionally NOT applied here — that file is
gitignored and per-user; CI enforces structural cleanliness on every push.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from privacy_scan import scan_text, EMAIL_RE  # noqa: E402

SCANNED_DIRS = ["tools", "tests", "config", "skill", "docs", "scripts"]


def test_real_email_is_flagged():
    assert scan_text("reach me at person@realstartup.io today", [])


def test_example_domains_are_allowed():
    assert scan_text("write to you@example.com or jobs@acme.com", []) == []


def test_phone_number_is_flagged():
    assert scan_text("call 415-555-0199 anytime", [])


def test_comp_figure_is_flagged():
    assert scan_text("base is 185k", []) or scan_text("base is $185,000", [])


def test_denylist_term_is_flagged():
    assert scan_text("this mentions Wayne Enterprises", ["wayne enterprises"])


def test_committed_tree_has_no_structural_pii():
    problems = []
    for d in SCANNED_DIRS:
        base = os.path.join(ROOT, d)
        for root, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for name in files:
                if name in ("test_privacy.py",) or name.endswith((".pyc", ".png", ".zip")):
                    continue
                path = os.path.join(root, name)
                try:
                    text = open(path, encoding="utf-8").read()
                except (UnicodeDecodeError, OSError):
                    continue
                hits = scan_text(text, [])  # structural only, no user denylist
                if hits:
                    problems.append((os.path.relpath(path, ROOT), hits[:3]))
    assert not problems, problems


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
