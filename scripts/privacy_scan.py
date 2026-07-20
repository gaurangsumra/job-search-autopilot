#!/usr/bin/env python3
"""
privacy_scan.py — the clean-room privacy gate.

This is what keeps personal data out of a public repo. It runs in three places
that must all agree: the pre-commit hook, the CI job, and tests/test_privacy.py.

It flags two kinds of leak:

  1. STRUCTURAL PII — real email addresses and phone numbers, detected by shape.
     Example/test domains (example.com, acme.com, ...) are allow-listed so
     fixtures keep working. Anything else fails.

  2. DENYLIST TERMS — names, employers, schools, and other identity tokens that
     belong to whoever ported this repo. These are user-specific, so they are
     NOT hard-coded here (hard-coding them would itself leak the very identity
     we are trying to scrub). Instead they live in a gitignored denylist file
     (default: .privacy-denylist.txt at the repo root), one term per line. Each
     adopter fills it with their own tokens and runs the scan before going
     public. If the file is absent, the structural checks still run.

Usage:
    python3 scripts/privacy_scan.py [paths...]      # scan given files/dirs
    python3 scripts/privacy_scan.py --staged        # scan git-staged files
    python3 scripts/privacy_scan.py                 # scan the whole repo

Exit 0 = clean, 1 = at least one hit (prints file:line:reason for each).

No third-party deps — stdlib only, so pre-commit and CI need nothing installed.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DENYLIST_FILE = os.path.join(REPO_ROOT, ".privacy-denylist.txt")

# Email domains understood to be fictional and safe in tests/docs.
ALLOWED_EMAIL_DOMAINS = {
    "example.com", "example.org", "example.net", "test.com", "test.org",
    "acme.com", "company.com", "localhost", "email.com", "domain.com",
}

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", "node_modules",
             ".venv", "venv", "dist", "build", ".ruff_cache"}
SKIP_SUFFIXES = {".pyc", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".docx", ".xlsx",
                 ".zip", ".db", ".sqlite", ".ico", ".woff", ".woff2"}
SKIP_NAMES = {os.path.basename(DENYLIST_FILE), "test_privacy.py"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")
# North-American phone numbers. Requires separators/parentheses so it does not
# match version strings or long IDs.
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[\s.\-])?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)")
# Salary-shaped tokens (three-digit-k, or dollar-thousands) that would pin pay.
COMP_RE = re.compile(r"(?<![\w$])\$?\d{3}k\b|\$\d{3},\d{3}\b", re.I)


def _load_denylist() -> list:
    if not os.path.exists(DENYLIST_FILE):
        return []
    terms = []
    for line in open(DENYLIST_FILE, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#"):
            terms.append(line.lower())
    return terms


def _iter_files(paths: list):
    for p in paths:
        if os.path.isfile(p):
            yield p
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                if name in SKIP_NAMES:
                    continue
                if any(name.endswith(s) for s in SKIP_SUFFIXES):
                    continue
                yield os.path.join(root, name)


def _staged_files() -> list:
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
        capture_output=True, text=True, cwd=REPO_ROOT)
    return [os.path.join(REPO_ROOT, f) for f in out.stdout.split() if f]


def scan_text(text: str, denylist: list) -> list:
    """Return (line_number, reason) for every hit in text."""
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        low = line.lower()
        for m in EMAIL_RE.finditer(line):
            dom = m.group(1).lower()
            allowed = any(dom == a or dom.endswith("." + a)
                          for a in ALLOWED_EMAIL_DOMAINS)
            if not allowed:
                hits.append((i, "email address: " + m.group(0)))
        if PHONE_RE.search(line):
            hits.append((i, "phone-number pattern"))
        if COMP_RE.search(line):
            hits.append((i, "compensation figure"))
        for term in denylist:
            if term in low:
                hits.append((i, "denylisted term: " + repr(term)))
    return hits


def scan_paths(paths: list) -> int:
    denylist = _load_denylist()
    total = 0
    for path in _iter_files(paths):
        try:
            text = open(path, encoding="utf-8").read()
        except (UnicodeDecodeError, OSError):
            continue
        for line_no, reason in scan_text(text, denylist):
            rel = os.path.relpath(path, REPO_ROOT)
            print(rel + ":" + str(line_no) + ": " + reason)
            total += 1
    return total


def main(argv: list) -> int:
    if "--staged" in argv:
        targets = _staged_files()
    else:
        targets = [a for a in argv if not a.startswith("-")] or [REPO_ROOT]
    hits = scan_paths(targets)
    if hits:
        print("\nPRIVACY SCAN FAILED: " + str(hits) + " hit(s). Nothing personal ships.",
              file=sys.stderr)
        return 1
    print("privacy scan clean.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
