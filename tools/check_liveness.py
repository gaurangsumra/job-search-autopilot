#!/usr/bin/env python3
"""
check_liveness.py — deterministic dead-link guard for the job pipeline.

The recurring failure in this system (see config/portals.yml postmortems (your own dead-link notes)) is
logging or applying to postings that have already closed. The model eyeballing a
page is unreliable. This does it mechanically.

Usage:
    python3 check_liveness.py <url> [<url> ...]
    python3 check_liveness.py --queue        # check every url in application-queue/
    echo "url1\nurl2" | python3 check_liveness.py -

Exit code 0 if ALL urls are live, 1 if any is dead/uncertain.
Prints one line per url:  LIVE | DEAD | UNCERTAIN  <reason>  <url>

No third-party deps — stdlib only (urllib). Honors the dead-page signatures
catalogued from real dead-link postmortems: expired-posting redirects,
generic-landing bounces, silent redirect-to-error pages, and JS-shell SPAs.
"""
import sys
import re
import urllib.request
import urllib.error
from datetime import datetime, timezone

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "\
     "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"

# Phrases that mean "closed", drawn from the portals.yml postmortems.
DEAD_SIGNATURES = [
    "no longer accepting applications",
    "this position has been filled",
    "position is no longer available",
    "this job is no longer active",
    "the job you are looking for",          # greenhouse/ashby not-found copy
    "job not found",
    "posting is closed",
    "we are no longer accepting",
    "role has been filled",
]

# If we get redirected to one of these, the specific posting is gone even if 200.
GENERIC_LANDING = [
    re.compile(r"/jobs/?$"),
    re.compile(r"/careers/?$"),
    re.compile(r"/search/?$"),
    re.compile(r"greenhouse\.io/?$"),
]

# Ashby (and some SPAs) return a JS shell, not a 404, for both live and dead
# postings. A 200 JS shell is therefore UNCERTAIN, not LIVE — confirm via search.
JS_SHELL_HINTS = ["<div id=\"root\"></div>", "enable javascript", "loading…", "window.__AshbyData"]


def check(url: str):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            final = resp.geturl()
            status = resp.getcode()
            body = resp.read(60000).decode("utf-8", "ignore").lower()
    except urllib.error.HTTPError as e:
        return "DEAD", f"http {e.code}"
    except urllib.error.URLError as e:
        return "UNCERTAIN", f"unreachable: {e.reason}"
    except Exception as e:  # noqa
        return "UNCERTAIN", f"error: {e}"

    if status >= 400:
        return "DEAD", f"http {status}"

    # Redirected away from the specific posting to a generic landing page.
    if final.rstrip("/") != url.rstrip("/"):
        for pat in GENERIC_LANDING:
            if pat.search(final):
                return "DEAD", f"redirected to landing: {final}"

    for sig in DEAD_SIGNATURES:
        if sig in body:
            return "DEAD", f"closed-copy: '{sig}'"

    if any(h.lower() in body for h in JS_SHELL_HINTS) and len(body) < 4000:
        return "UNCERTAIN", "js shell — confirm via site: search before trusting"

    return "LIVE", f"http {status}"


def gather_urls(args):
    if args == ["-"]:
        return [l.strip() for l in sys.stdin if l.strip()]
    if args == ["--queue"]:
        import glob, os
        here = os.path.dirname(os.path.abspath(__file__))
        qdir = os.path.join(here, "..", "data", "application-queue")
        urls = []
        for f in glob.glob(os.path.join(qdir, "*.md")):
            with open(f, "r", encoding="utf-8") as fh:
                m = re.search(r"^url:\s*(\S+)", fh.read(), re.M)
                if m:
                    urls.append(m.group(1))
        return urls
    return args


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    urls = gather_urls(args)
    all_live = True
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for u in urls:
        verdict, reason = check(u)
        if verdict != "LIVE":
            all_live = False
        print(f"{verdict:9} {reason:42} {u}")
    print(f"# checked {len(urls)} url(s) at {ts}")
    sys.exit(0 if all_live else 1)


if __name__ == "__main__":
    main()
