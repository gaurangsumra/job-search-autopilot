#!/usr/bin/env python3
"""
Store tests. Run with: python3 tests/test_store.py
Covers dedup idempotency, per-company / daily counts, and the
mark-after-persistence ordering invariant.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from store import Store, compute_hash  # noqa: E402


def _store():
    return Store(":memory:").connect()


def test_hash_is_normalized():
    assert compute_hash("https://X/Job ", "Role A") == compute_hash("https://x/job", "role a")


def test_mark_seen_idempotent():
    s = _store()
    assert not s.is_seen("https://a", "PM")
    s.mark_seen("https://a", "PM")
    s.mark_seen("https://a", "PM")   # second call must not error or duplicate
    assert s.is_seen("https://a", "PM")
    n = s.conn.execute("SELECT COUNT(*) c FROM seen_urls").fetchone()["c"]
    assert n == 1, n


def test_record_application_marks_seen_after_persist():
    s = _store()
    app_id = s.record_application("Acme", "PM", "https://p", fit_score=4.0)
    # the application row exists AND the url is now seen (ordering: row first)
    row = s.conn.execute("SELECT status FROM applications WHERE id=?", (app_id,)).fetchone()
    assert row["status"] == "staged"
    assert s.is_seen("https://p")


def test_submitted_counts():
    s = _store()
    assert s.has_applied_to_company("Acme") == 0
    a = s.record_application("Acme", "PM", "https://p1")
    s.record_application("Acme", "PM2", "https://p2")
    # staged rows do NOT count as submitted
    assert s.has_applied_to_company("Acme") == 0
    s.mark_submitted(a)
    assert s.has_applied_to_company("acme") == 1   # case-insensitive
    assert s.submitted_today() == 1


def test_mark_submitted_sets_applied_action():
    s = _store()
    a = s.record_application("Beta", "PM", "https://r")
    s.mark_submitted(a)
    row = s.conn.execute("SELECT action FROM seen_urls WHERE hash=?", (a,)).fetchone()
    assert row["action"] == "Applied"


def test_apply_queue_can_select_new_roles_without_prefilled_starvation():
    s = _store()
    old = s.record_application("OldCo", "Top PM", "https://old", fit_score=5.0)
    s.mark_prefilled(old)
    s.record_application("NewCo", "New PM", "https://new", fit_score=4.0)

    broad = s.apply_queue()
    assert [r["status"] for r in broad] == ["prefilled", "staged"]

    new_only = s.apply_queue(statuses=("staged",))
    assert [(r["company"], r["status"]) for r in new_only] == [("NewCo", "staged")]


def test_apply_queue_empty_status_filter_is_empty():
    s = _store()
    s.record_application("Acme", "PM", "https://p")
    assert s.apply_queue(statuses=()) == []


def test_submitted_role_does_not_hide_other_same_company_review_work():
    s = _store()
    submitted = s.record_application("Globex", "Role One", "https://a/one")
    s.mark_submitted(submitted)
    s.record_application("Globex", "Role Two", "https://a/two", fit_score=4.5)
    assert [(r["company"], r["role"]) for r in s.apply_queue()] == [
        ("Globex", "Role Two")
    ]


def test_email_event_ledger_is_idempotent_and_joined_to_application():
    s = _store()
    app_id = s.record_application("Acme", "Product Manager", "https://acme/jobs/1")

    inserted = s.record_email_event(
        "event-1", application_id=app_id, received_at="2026-07-13T10:00:00+00:00",
        event_type="confirm", match_status="matched", matched_company="Acme",
        sender="jobs@acme.com", subject="Thank you for applying to Acme",
        source_account="applications@example.com", message_id="<one@acme>")
    duplicate = s.record_email_event(
        "event-1", application_id=app_id, received_at="2026-07-13T10:00:00+00:00",
        event_type="confirm", match_status="matched", matched_company="Acme")

    assert inserted is True
    assert duplicate is False
    events = [dict(row) for row in s.email_events()]
    assert len(events) == 1
    assert events[0]["company"] == "Acme"
    assert events[0]["role"] == "Product Manager"


def test_email_event_ledger_upgrades_a_prior_unmatched_event():
    s = _store()
    app_id = s.record_application("Acme", "Product Manager", "https://acme/jobs/1")
    inserted = s.record_email_event(
        "event-1", received_at="2026-07-13T10:00:00+00:00",
        event_type="rejected", match_status="unmatched",
        sender="jobs@acme.com", subject="Application update")
    inserted_again = s.record_email_event(
        "event-1", application_id=app_id, received_at="2026-07-13T10:00:00+00:00",
        event_type="rejected", match_status="matched", matched_company="Acme",
        sender="jobs@acme.com", subject="Application update")

    assert inserted is True
    assert inserted_again is False
    event = s.email_events()[0]
    assert event["match_status"] == "matched"
    assert event["application_id"] == app_id
    assert event["company"] == "Acme"


def test_migrate_scan_history(tmpdir_path=None):
    s = _store()
    md = os.path.join(os.path.dirname(__file__), "_sample_scan_history.md")
    with open(md, "w", encoding="utf-8") as fh:
        fh.write(
            "| Date | Company | Role | URL | Action |\n"
            "|---|---|---|---|---|\n"
            "| 2026-06-01 | Acme | PM | https://jobs.ashbyhq.com/acme/abc | New |\n"
            "| 2026-06-02 | Beta | PM | https://jobs.ashbyhq.com/beta/def | New |\n"
        )
    try:
        n = s.migrate_scan_history(md)
        assert n == 2, n
        assert s.is_seen("https://jobs.ashbyhq.com/acme/abc", "PM")
        # idempotent: second run inserts nothing
        assert s.migrate_scan_history(md) == 0
    finally:
        os.remove(md)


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
        except Exception as e:  # surface real errors too
            print(f"ERROR {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{passed}/{len(fns)} passed")
    sys.exit(0 if passed == len(fns) else 1)
