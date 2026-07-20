#!/usr/bin/env python3
"""
reconcile tests — the state-confirmation loop. Uses an in-memory store and fake
messages (no inbox, no personal data). Proves the load-bearing invariants:
submissions confirm only here, outcomes land only on submitted rows, ambiguous
mail never mutates a row, non-job mail is ignored, and outreach stops on reply.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from store import Store  # noqa: E402
import reconcile as R  # noqa: E402


def _store():
    return Store(":memory:").connect()


def _msg(from_addr, subject, body="", date="2026-07-13T10:00:00+00:00", mid="m1"):
    return dict(from_addr=from_addr, subject=subject, body=body, date=date, message_id=mid)


def test_confirm_flips_staged_to_submitted():
    s = _store()
    aid = s.record_application("Acme", "Product Manager", "https://acme/jobs/1")
    out = R.reconcile(s, [_msg("jobs@greenhouse.example.com",
                               "Thank you for applying to Acme")])
    assert out["confirmed"] == 1
    row = s.conn.execute("SELECT status FROM applications WHERE id=?", (aid,)).fetchone()
    assert row["status"] == "submitted"


def test_rejection_only_lands_on_submitted_row():
    s = _store()
    aid = s.record_application("Acme", "Product Manager", "https://acme/jobs/1")
    # rejection while still staged: no outcome, no crash
    R.reconcile(s, [_msg("jobs@greenhouse.example.com", "Your Acme application",
                         "Unfortunately we are moving forward with other candidates")])
    row = s.conn.execute("SELECT status, outcome FROM applications WHERE id=?", (aid,)).fetchone()
    assert row["outcome"] is None
    # now submitted, then rejection records
    s.mark_submitted(aid)
    out = R.reconcile(s, [_msg("jobs@greenhouse.example.com", "Update on your Acme application",
                              "Unfortunately we will not be moving forward", mid="m2")])
    assert out["outcomes_recorded"] == 1
    row = s.conn.execute("SELECT outcome FROM applications WHERE id=?", (aid,)).fetchone()
    assert row["outcome"] == "rejected"


def test_ambiguous_company_does_not_mutate_any_row():
    s = _store()
    a1 = s.record_application("Globex", "PM Ads", "https://g/1")
    a2 = s.record_application("Globex", "PM Cloud", "https://g/2")
    out = R.reconcile(s, [_msg("careers@greenhouse.example.com", "Your Globex application",
                              "Thanks for applying. We received your application.")])
    # two unsubmitted Globex rows, no role named -> stays ambiguous, nothing flips
    assert out["confirmed"] == 0 and out["ambiguous"] == 1
    for aid in (a1, a2):
        row = s.conn.execute("SELECT status FROM applications WHERE id=?", (aid,)).fetchone()
        assert row["status"] == "staged"


def test_single_unsubmitted_confirm_is_safely_attributed():
    s = _store()
    a1 = s.record_application("Globex", "PM Ads", "https://g/1")
    a2 = s.record_application("Globex", "PM Cloud", "https://g/2")
    s.mark_submitted(a1)  # one already submitted; the receipt must be the other
    out = R.reconcile(s, [_msg("careers@greenhouse.example.com", "Your Globex application",
                              "Thank you for applying to Globex")])
    assert out["confirmed"] == 1
    assert s.conn.execute("SELECT status FROM applications WHERE id=?", (a2,)).fetchone()["status"] == "submitted"


def test_non_job_application_is_ignored():
    s = _store()
    s.record_application("FinBank", "Product Manager", "https://c/1")
    out = R.reconcile(s, [_msg("noreply@finbank.example.com", "Your credit card application",
                              "Your credit card application was received")])
    assert out["confirmed"] == 0 and out["email_events_added"] == 0


def test_dry_run_writes_nothing():
    s = _store()
    aid = s.record_application("Acme", "Product Manager", "https://acme/jobs/1")
    out = R.reconcile(s, [_msg("jobs@greenhouse.example.com", "Thank you for applying to Acme")],
                      apply=False)
    assert out["confirmed"] == 1  # would-confirm count
    assert s.conn.execute("SELECT status FROM applications WHERE id=?", (aid,)).fetchone()["status"] == "staged"


def test_outreach_stops_on_reply_and_suppresses_person():
    s = _store()
    aid = s.record_application("Acme", "Product Manager", "https://acme/jobs/1")
    s.mark_submitted(aid)
    s.record_outreach(aid, company="Acme", person_name="Jane Rivera",
                      person_key=s.person_key("Jane Rivera", "Acme"),
                      email="jane@acme.com", email_status="verified")
    s.attach_draft(aid, "draft-1")
    s.mark_outreach_sent(aid)
    stopped = R.reconcile_outreach_replies(
        s, [_msg("jane@acme.com", "Re: your note", "happy to chat")])
    assert stopped == 1
    assert s.get_outreach(aid)["status"] == "replied"
    assert s.is_do_not_contact(s.person_key("Jane Rivera", "Acme"))


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
