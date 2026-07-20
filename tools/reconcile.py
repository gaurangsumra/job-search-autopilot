#!/usr/bin/env python3
"""
reconcile.py — close the loop: read recruiting mail and write outcomes back onto
the applications (and outreach) tables. Deterministic keyword rules, no LLM.

This module is load-bearing. Two states are ONLY ever confirmed here:
  1. A staged/prefilled application flips to `submitted` when an ATS
     "application received" email is matched (mark-after-persistence: the queue
     stops re-surfacing a role only once its receipt is seen).
  2. Outreach `stop-on-reply`: a reply from a contacted person permanently ends
     that outreach ladder and adds the person to do-not-contact.

It is source-agnostic. Callers hand it a list of Message dicts:
    {"from_addr": str, "subject": str, "body": str,
     "date": datetime|iso-str|None, "message_id": str}
Skill mode builds these from the Gmail MCP; a CLI user can build them from IMAP;
tests build fakes. CLI-standalone users without an inbox connector confirm
submissions manually (store.mark_submitted) — documented in the setup guide.

Matching is conservative on purpose: a message counts for a company only when
the company name appears in the original sender or subject. Anything ambiguous
stays queued for manual review rather than mutating the wrong application.
Pure stdlib.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

ATS_DOMAINS = ("greenhouse", "ashbyhq", "lever.co", "hire.lever", "myworkday",
               "workday", "icims", "smartrecruiters", "jobvite", "successfactors",
               "wellfound", "rippling", "gem.com")

# Order matters: REJECT beats INTERVIEW beats CONFIRM within one message.
REJECT = re.compile(
    r"unfortunately|not (?:to )?mov(?:e|ing) forward|other candidates|"
    r"decided to (?:pursue|proceed with|move forward with) other|no longer under consideration|"
    r"will not be (?:moving|proceeding)|not been selected|pursue other applicants|"
    r"unable to (?:move|proceed)|position has been filled", re.I)
INTERVIEW = re.compile(
    r"interview|phone screen|schedule (?:a|some|your) (?:time|call|chat|conversation)|"
    r"next steps? in (?:the|our) (?:process|hiring)|would love to (?:chat|connect|speak)|"
    r"book a time|availability for a call|recruiter screen|hiring manager (?:call|chat)", re.I)
OFFER = re.compile(
    r"\boffer letter\b|\bjob offer\b|pleased to offer|extend (?:you )?an offer|"
    r"offer of employment", re.I)
CONFIRM = re.compile(
    r"application (?:was )?(?:received|submitted)|thank you for applying|"
    r"thanks for applying|we(?:'ve| have) received your application|"
    r"successfully submitted|your application to|received your application", re.I)
NON_JOB_APPLICATION = re.compile(
    r"(?:rental|lease|apartment|housing|mortgage|loan|credit card|admission|"
    r"university|school|insurance) application|application for (?:an? )?"
    r"(?:apartment|rental|lease|mortgage|loan|credit card|insurance)", re.I)
APPLICATION_CONTEXT = re.compile(
    r"your application|application (?:to|for|with|status)|thank you for applying|"
    r"your .{2,80} application|"
    r"thanks for applying|recruiter|recruiting|talent (?:team|acquisition)|"
    r"candidate|candidacy|hiring (?:team|manager|process)|interview process|"
    r"your interview|position you applied", re.I)


def company_tokens(company: str, aliases: dict | None = None) -> list:
    """Distinctive lowercase tokens for matching a company in email text: the
    full name plus its first word when reasonably unique."""
    co = (company or "").lower().strip()
    if not co:
        return []
    toks = [co]
    toks.extend((aliases or {}).get(co, ()))
    first = co.split()[0]
    if first != co and len(first) >= 4 and first not in ("the", "tech", "labs", "data"):
        toks.append(first)
    return toks


def matches(row_tokens, from_addr: str, subject: str, body: str) -> bool:
    from_l, subj_l = from_addr.lower(), subject.lower()
    is_ats = any(d in from_l for d in ATS_DOMAINS)
    head = subj_l + "\n" + body[:3000].lower()
    for t in row_tokens:
        # Company identity is trusted only in the original sender or subject —
        # ATS bodies carry unrelated names in links/legal copy. Deliberate
        # false-negative bias: uncertain receipts stay queued for review.
        if is_ats and (t in from_l or t in subj_l):
            return True
        if (t in from_l or t in subj_l) and APPLICATION_CONTEXT.search(head):
            return True
    return False


def role_is_named(role: str, text: str) -> bool:
    normalize = lambda v: re.sub(r"[^a-z0-9]+", " ", (v or "").lower()).strip()
    role_l = normalize(role)
    return len(role_l) >= 8 and role_l in normalize(text)


def classify_kind(subject: str, text: str):
    """Classify recruiting mail while excluding common non-job applications."""
    if NON_JOB_APPLICATION.search(text):
        return None
    return ("rejected" if REJECT.search(text)
            else "offer" if OFFER.search(text)
            else "confirm" if CONFIRM.search(subject)
            else "interview" if INTERVIEW.search(text)
            else "confirm" if CONFIRM.search(text) else None)


def disambiguate(candidate_rows, kind: str, text: str):
    """Resolve a multi-candidate company match to a single row, safest first.
    Returns (rows, resolved_by). rows is one element when safe, else []."""
    role_matches = [r for r in candidate_rows if role_is_named(r["role"], text)]
    if len(role_matches) == 1:
        return role_matches, "role_named"
    if kind == "confirm":
        companies = {(r["company"] or "").strip().casefold() for r in candidate_rows}
        if len(companies) == 1:
            unsub = [r for r in candidate_rows if r["status"] in ("staged", "prefilled")]
            if len(unsub) == 1:
                return unsub, "single_unsubmitted"
    return [], None


def event_id(message: dict, kind: str):
    message_id = (message.get("message_id") or "").strip()
    basis = message_id or "|".join([
        str(message.get("date", "")), message.get("from_addr", ""),
        message.get("subject", ""), kind])
    return hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest(), message_id


def needs_review(event: dict) -> bool:
    if event["event_type"] not in ("confirm", "interview", "offer", "rejected"):
        return False
    if event["match_status"] == "ambiguous":
        return True
    if event["match_status"] == "unmatched":
        return any(d in (event["sender"] or "").lower() for d in ATS_DOMAINS)
    return False


def _to_dt(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def reconcile(store, messages, *, aliases: dict | None = None,
              source_account: str = "", apply: bool = True) -> dict:
    """Reconcile recruiting `messages` against tracked applications.

    Confirms submissions and records outcomes in date order (latest signal per
    application wins). Returns a summary dict. When apply=False, nothing is
    written — a dry run that still reports what would change."""
    rows = store.tracked_applications()
    events = []           # (date, row, kind, subject, resolved_by)
    email_events_added = 0
    ambiguous = unmatched = 0

    for msg in messages:
        from_addr = msg.get("from_addr", "") or ""
        subject = msg.get("subject", "") or ""
        body = msg.get("body", "") or ""
        text = subject + "\n" + body
        kind = classify_kind(subject, text)
        if (not kind and re.search(r"\bapplication\b", subject, re.I)
                and not NON_JOB_APPLICATION.search(text)):
            generic = [r for r in rows
                       if matches(company_tokens(r["company"], aliases),
                                  from_addr, subject, text.lower())]
            if generic:
                kind = "confirm"
        if not kind:
            continue
        d = _to_dt(msg.get("date"))
        cand = [r for r in rows
                if matches(company_tokens(r["company"], aliases),
                           from_addr, subject, text.lower())]
        candidate_companies = sorted({r["company"] for r in cand})
        resolved_by = None
        if len(cand) > 1:
            cand, resolved_by = disambiguate(cand, kind, text)
        matched = cand[0] if len(cand) == 1 else None
        match_status = ("matched" if matched else
                        "ambiguous" if candidate_companies else "unmatched")
        if match_status == "ambiguous":
            ambiguous += 1
        elif match_status == "unmatched":
            unmatched += 1
        eid, message_id = event_id(msg, kind)
        if apply:
            email_events_added += store.record_email_event(
                eid, application_id=matched["id"] if matched else None,
                received_at=d.astimezone(timezone.utc).isoformat(timespec="seconds"),
                event_type=kind, match_status=match_status,
                matched_company=(matched["company"] if matched else
                                 ", ".join(candidate_companies)),
                sender=from_addr, subject=subject,
                source_account=source_account, message_id=message_id)
        if matched and (
                (kind == "confirm" and matched["status"] in ("staged", "prefilled"))
                or (kind != "confirm" and matched["status"] == "submitted")):
            events.append((d, matched, kind, subject, resolved_by))

    events.sort(key=lambda e: e[0])
    confirmed = updated = 0
    for d, row, kind, subject, resolved_by in events:
        current = store.conn.execute(
            "SELECT status, outcome FROM applications WHERE id = ?",
            (row["id"],)).fetchone()
        if current is None:
            continue
        if kind == "confirm":
            if current["status"] in ("staged", "prefilled"):
                if apply:
                    store.mark_submitted(row["id"])
                confirmed += 1
        else:
            if current["status"] == "submitted" and current["outcome"] != kind:
                if apply:
                    store.record_outcome(
                        row["id"], kind, note=subject,
                        when=d.astimezone(timezone.utc).isoformat(timespec="seconds"))
                updated += 1

    return {"confirmed": confirmed, "outcomes_recorded": updated,
            "email_events_added": email_events_added,
            "ambiguous": ambiguous, "unmatched": unmatched,
            "messages_scanned": len(list(messages))}


def reconcile_outreach_replies(store, messages, *, apply: bool = True) -> int:
    """Stop-on-reply: for every tracked outreach whose contact replied, end the
    ladder and suppress the person. A reply is a message whose sender address or
    name matches a contacted person on an active (drafted/sent/bumped) row.
    Returns the number of ladders stopped."""
    active = store.outreach_rows(statuses=("drafted", "sent", "bumped"))
    stopped = 0
    for row in active:
        email = (row["email"] or "").lower().strip()
        name = (row["person_name"] or "").lower().strip()
        for msg in messages:
            frm = (msg.get("from_addr", "") or "").lower()
            if (email and email in frm) or (name and len(name) >= 5 and name in frm):
                if apply:
                    store.mark_outreach_replied(row["application_id"])
                stopped += 1
                break
    return stopped
