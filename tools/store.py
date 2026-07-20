#!/usr/bin/env python3
"""
store.py — durable dedup + application state, SQLite (stdlib sqlite3).

Replaces grep-over-scan-history.md with a real, idempotent store. Core tables:

  seen_urls     content-hash ledger for dedup (one row per posting ever seen)
  applications  pipeline state per role (staged -> submitted), with the
                crash-safety invariant below.
  application_email_events  append-only, de-duplicated recruiting email ledger.

INVARIANT (borrowed from lab2scale base_agent: "mark seen only AFTER
persistence"): never record a URL as seen/applied until the durable write that
depends on it has committed; never mark an application `submitted` until the
submit is CONFIRMED. So an interrupted run re-processes rather than silently
dropping or double-submitting. `record_application()` and `mark_submitted()`
enforce the ordering.

Default DB lives next to the data dir: data/jobsearch.db
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
# DB lives under data/ by default; override with the JOBSEARCH_DB env var.
DEFAULT_DB = os.environ.get(
    "JOBSEARCH_DB", os.path.join(_HERE, "..", "data", "jobsearch.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_urls (
    hash        TEXT PRIMARY KEY,      -- sha256(normalized url + '|' + title)
    url         TEXT NOT NULL,
    company     TEXT,
    role        TEXT,
    action      TEXT,                  -- New | Filtered | Stale | Applied
    first_seen  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS applications (
    id           TEXT PRIMARY KEY,     -- same content hash as seen_urls
    company      TEXT NOT NULL,
    role         TEXT NOT NULL,
    url          TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'staged',  -- staged|approved|auto_submit_eligible|submitted|held|dropped
    fit_score    REAL,
    fit_reason   TEXT,
    fit_decision TEXT,
    fit_confidence TEXT,
    fit_model_version TEXT,
    profile_version TEXT,
    application_priority_score INTEGER,
    application_priority TEXT,
    jd_hash      TEXT,
    jd_fetched_at TIMESTAMP,
    fit_audit_json TEXT,
    resume_path  TEXT,
    staged_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    submitted_at TIMESTAMP            -- set ONLY after a confirmed submit
);

CREATE INDEX IF NOT EXISTS idx_apps_company ON applications(company);
CREATE INDEX IF NOT EXISTS idx_apps_status  ON applications(status);

CREATE TABLE IF NOT EXISTS application_email_events (
    event_id        TEXT PRIMARY KEY,
    application_id  TEXT,
    received_at     TIMESTAMP,
    event_type      TEXT NOT NULL,     -- confirm | rejected | interview | offer
    match_status    TEXT NOT NULL,     -- matched | ambiguous | unmatched
    matched_company TEXT,
    sender          TEXT,
    subject         TEXT,
    source_account  TEXT,
    message_id      TEXT,
    recorded_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(application_id) REFERENCES applications(id)
);

CREATE INDEX IF NOT EXISTS idx_email_events_received
    ON application_email_events(received_at);
CREATE INDEX IF NOT EXISTS idx_email_events_application
    ON application_email_events(application_id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- post-application hiring-manager outreach (revived 2026-07-19, drafts-only).
-- One row per application's outreach attempt. `status` walks the state machine
-- in OUTREACH_TRANSITIONS below; `sent` is reachable ONLY via mark_outreach_sent
-- after the inbox reconciler observes the message in Sent (mark-after-persistence,
-- same invariant as applications).
CREATE TABLE IF NOT EXISTS outreach (
    id               TEXT PRIMARY KEY,   -- = application id (one outreach per application)
    application_id   TEXT NOT NULL,
    company          TEXT,
    role             TEXT,
    job_url          TEXT,
    person_name      TEXT,
    person_title     TEXT,
    person_key       TEXT,               -- normalized cross-role identity (linkedin url, else name|company)
    apollo_person_id TEXT,
    source           TEXT,               -- apollo | fallback
    email            TEXT,
    email_status     TEXT,               -- verified | unverified | none
    status           TEXT NOT NULL DEFAULT 'identified',
    draft_id         TEXT,               -- gmail draft id (primary outreach)
    bump_draft_id    TEXT,               -- gmail draft id (5-7 day follow-up)
    evidence_ids     TEXT,               -- comma-separated candidate-evidence IDs cited
    reason           TEXT,               -- hold/ambiguity/suppression note
    credits_spent    INTEGER NOT NULL DEFAULT 0,
    identified_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    drafted_at       TIMESTAMP,
    sent_at          TIMESTAMP,          -- set ONLY by reconciler-confirmed mark_outreach_sent
    bumped_at        TIMESTAMP,
    replied_at       TIMESTAMP,
    updated_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(application_id) REFERENCES applications(id)
);

CREATE INDEX IF NOT EXISTS idx_outreach_status     ON outreach(status);
CREATE INDEX IF NOT EXISTS idx_outreach_person_key ON outreach(person_key);

-- append-only audit of every enrichment call, credit spend, and draft creation,
-- so the shared daily draft cap and total credit spend are derived from facts,
-- not mutable status columns.
CREATE TABLE IF NOT EXISTS outreach_events (
    event_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    outreach_id    TEXT,
    application_id TEXT,
    event_type     TEXT NOT NULL,      -- enrich | draft | bump_draft | send_observed | reply_observed
    credits_spent  INTEGER NOT NULL DEFAULT 0,
    detail         TEXT,
    created_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_outreach_events_created ON outreach_events(created_at);

-- people never to contact again (manual add, or auto after a reply).
CREATE TABLE IF NOT EXISTS outreach_do_not_contact (
    person_key TEXT PRIMARY KEY,
    reason     TEXT,
    added_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# Outreach state machine. `sent` is intentionally NOT a legal target here; the
# only path to `sent` is mark_outreach_sent(), which the inbox reconciler calls
# after seeing the message in Sent. Any other attempt raises IllegalTransition.
OUTREACH_TRANSITIONS = {
    "identified":       {"drafted", "suppressed", "hm_ambiguous", "no_verified_email", "credit_hold"},
    "hm_ambiguous":     {"identified", "suppressed"},
    "no_verified_email": {"identified", "suppressed"},
    "credit_hold":      {"identified", "drafted", "suppressed"},
    "drafted":          {"replied", "suppressed"},
    "sent":             {"bumped", "replied", "suppressed"},
    "bumped":           {"replied", "suppressed"},
    "replied":          set(),
    "suppressed":       set(),
}

OUTREACH_HOLD_STATUSES = {"hm_ambiguous", "no_verified_email", "credit_hold"}


class IllegalTransition(Exception):
    """Raised when an outreach status change is not permitted by the state machine."""

# Columns added after the original schema shipped (outcome loop, 2026-07-05).
# CREATE TABLE IF NOT EXISTS won't add columns to existing DBs, so connect()
# applies these idempotently via PRAGMA table_info.
_MIGRATE_COLUMNS = [
    ("applications", "outcome",      "TEXT"),       # rejected | interview | offer
    ("applications", "outcome_at",   "TIMESTAMP"),
    ("applications", "outcome_note", "TEXT"),       # e.g. the email subject
    ("applications", "fit_reason", "TEXT"),
    ("applications", "fit_decision", "TEXT"),
    ("applications", "fit_confidence", "TEXT"),
    ("applications", "fit_model_version", "TEXT"),
    ("applications", "profile_version", "TEXT"),
    ("applications", "application_priority_score", "INTEGER"),
    ("applications", "application_priority", "TEXT"),
    ("applications", "jd_hash", "TEXT"),
    ("applications", "jd_fetched_at", "TIMESTAMP"),
    ("applications", "fit_audit_json", "TEXT"),
]


def _normalize(text: str) -> str:
    return " ".join((text or "").split()).lower()


def compute_hash(url: str, title: str = "") -> str:
    """SHA-256 of normalized (url + '|' + title). The posting's stable id."""
    return hashlib.sha256(
        (_normalize(url) + "|" + _normalize(title)).encode("utf-8")
    ).hexdigest()


class Store:
    def __init__(self, db_path: str = DEFAULT_DB):
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> "Store":
        if self._conn is None:
            if self.db_path != ":memory:":
                parent = os.path.dirname(self.db_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
            self._conn = sqlite3.connect(self.db_path)
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(SCHEMA)
            for table, col, typ in _MIGRATE_COLUMNS:
                have = {r["name"] for r in
                        self._conn.execute(f"PRAGMA table_info({table})")}
                if col not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            self._conn.commit()
        return self

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "Store":
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Store not connected; call connect() first.")
        return self._conn

    # ----- dedup -----------------------------------------------------------

    def is_seen(self, url: str, title: str = "") -> bool:
        h = compute_hash(url, title)
        row = self.conn.execute(
            "SELECT 1 FROM seen_urls WHERE hash = ? LIMIT 1", (h,)
        ).fetchone()
        return row is not None

    def is_seen_url(self, url: str) -> bool:
        """Dedup by URL regardless of title (the stable identity for a posting).
        Matches both raw and normalized forms so cross-source repeats are caught."""
        n = _normalize(url)
        row = self.conn.execute(
            "SELECT 1 FROM seen_urls WHERE url = ? OR lower(url) = ? "
            "OR replace(rtrim(url,'/'),' ','') = ? LIMIT 1",
            (url, url.lower(), n.replace(" ", "")),
        ).fetchone()
        return row is not None

    def mark_seen(self, url: str, title: str = "", *, company="", role="", action="New") -> str:
        """Idempotent. Returns the hash. Call this only AFTER any dependent
        durable write (e.g. the queue file / application row) has committed."""
        h = compute_hash(url, title)
        self.conn.execute(
            "INSERT OR IGNORE INTO seen_urls (hash, url, company, role, action) "
            "VALUES (?, ?, ?, ?, ?)",
            (h, url, company, role, action),
        )
        self.conn.commit()
        return h

    # ----- application state ----------------------------------------------

    def has_applied_to_company(self, company: str) -> int:
        """How many applications already submitted to this company (case-insensitive)."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM applications "
            "WHERE lower(company) = lower(?) AND status = 'submitted'",
            (company,),
        ).fetchone()
        return int(row["n"])

    def submitted_today(self, day: str | None = None) -> int:
        """Count of applications submitted on `day` (YYYY-MM-DD, default today UTC)."""
        day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM applications "
            "WHERE status = 'submitted' AND substr(submitted_at,1,10) = ?",
            (day,),
        ).fetchone()
        return int(row["n"])

    def record_application(self, company, role, url, *, fit_score=None, resume_path=None,
                           status="staged", title="", fit_reason=None,
                           fit_decision=None, fit_confidence=None,
                           fit_model_version=None, profile_version=None,
                           application_priority_score=None, application_priority=None,
                           jd_hash=None, jd_fetched_at=None, fit_audit=None) -> str:
        """Persist an application row FIRST, then mark its URL seen. Ordering is the
        crash-safety invariant: if we die between the two, the URL is simply
        re-processed next run (no silent drop). Returns the application id."""
        app_id = compute_hash(url, title)
        audit_json = None
        if fit_audit is not None:
            import json
            audit_json = json.dumps(fit_audit, sort_keys=True)
        self.conn.execute(
            "INSERT OR IGNORE INTO applications "
            "(id, company, role, url, status, fit_score, fit_reason, fit_decision, "
            "fit_confidence, fit_model_version, profile_version, jd_hash, "
            "application_priority_score, application_priority, jd_fetched_at, "
            "fit_audit_json, resume_path) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (app_id, company, role, url, status, fit_score, fit_reason, fit_decision,
             fit_confidence, fit_model_version, profile_version, jd_hash,
             application_priority_score, application_priority, jd_fetched_at,
             audit_json, resume_path),
        )
        self.conn.commit()                       # 1) durable application row
        self.mark_seen(url, title, company=company, role=role, action="New")  # 2) then seen
        return app_id

    def mark_submitted(self, app_id: str) -> None:
        """Set status=submitted ONLY after the submit is confirmed by the caller
        (e.g. Chrome saw the confirmation page). Never call this optimistically."""
        self.conn.execute(
            "UPDATE applications SET status = 'submitted', "
            "submitted_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), app_id),
        )
        self.conn.execute(
            "UPDATE seen_urls SET action = 'Applied' WHERE hash = ?", (app_id,)
        )
        self.conn.commit()

    def set_status(self, app_id: str, status: str) -> None:
        self.conn.execute(
            "UPDATE applications SET status = ? WHERE id = ?", (status, app_id)
        )
        self.conn.commit()

    # ----- outcome loop (Gmail responses -> rubric calibration) -------------

    def record_outcome(self, app_id: str, outcome: str, note: str = "",
                       when: str | None = None) -> None:
        """Record an ATS/recruiter response for a submitted application.
        outcome: rejected | interview | offer. Latest email wins (outcomes.py
        processes messages in date order, so a rejection after an interview
        invite correctly ends as 'rejected')."""
        self.conn.execute(
            "UPDATE applications SET outcome = ?, outcome_at = ?, outcome_note = ? "
            "WHERE id = ?",
            (outcome, when or datetime.now(timezone.utc).isoformat(timespec="seconds"),
             note[:200], app_id),
        )
        self.conn.commit()

    def record_email_event(self, event_id: str, *, event_type: str,
                           match_status: str, received_at: str | None = None,
                           application_id: str | None = None,
                           matched_company: str = "", sender: str = "",
                           subject: str = "", source_account: str = "",
                           message_id: str = "") -> bool:
        """Append one recruiting email event exactly once.

        Returns True only when a new row is inserted. The caller supplies a
        deterministic event_id so the inbox overlap window and forwarded copies
        never duplicate dashboard history.
        """
        existing = self.conn.execute(
            "SELECT match_status FROM application_email_events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        self.conn.execute(
            "INSERT INTO application_email_events "
            "(event_id, application_id, received_at, event_type, match_status, "
            "matched_company, sender, subject, source_account, message_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(event_id) DO UPDATE SET "
            "application_id = excluded.application_id, "
            "match_status = excluded.match_status, "
            "matched_company = excluded.matched_company "
            "WHERE application_email_events.match_status != 'matched' "
            "AND excluded.match_status = 'matched'",
            (event_id, application_id, received_at, event_type, match_status,
             matched_company[:200], sender[:300], subject[:500],
             source_account[:200], message_id[:500]),
        )
        self.conn.commit()
        return existing is None

    def email_events(self):
        """Chronological recruiting-email ledger for reporting/export."""
        return self.conn.execute(
            "SELECT e.event_id, e.application_id, e.received_at, e.event_type, "
            "e.match_status, e.matched_company, e.sender, e.subject, "
            "e.source_account, e.message_id, e.recorded_at, a.company, a.role "
            "FROM application_email_events e "
            "LEFT JOIN applications a ON a.id = e.application_id "
            "ORDER BY coalesce(e.received_at, e.recorded_at), e.event_id"
        ).fetchall()

    def tracked_applications(self):
        """All rows outcomes.py may need to update: anything staged onward."""
        return self.conn.execute(
            "SELECT id, company, role, url, status, outcome, submitted_at "
            "FROM applications").fetchall()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.conn.commit()

    # ----- durable apply queue --------------------------------------------
    # The queue is the single source of truth for auto-apply, replacing the
    # ephemeral last-scan.json. A fit-worthy role recorded here survives every
    # subsequent scan overwrite and keeps re-surfacing until it is submitted or
    # dropped — so nothing worth pursuing silently falls off the list.

    def stage_application(self, company, role, url, *, fit_score=None, title="",
                          fit_reason=None, fit_decision=None, fit_confidence=None,
                          fit_model_version=None, profile_version=None,
                          application_priority_score=None, application_priority=None,
                          jd_hash=None, jd_fetched_at=None, fit_audit=None,
                          status="staged") -> str:
        """Idempotently add a fit-worthy role to the apply queue as 'staged'. If a
        row for this posting already exists (any status), it is left untouched, so
        a role already 'prefilled'/'submitted' is never reset."""
        return self.record_application(
            company, role, url, fit_score=fit_score, status=status, title=title,
            fit_reason=fit_reason, fit_decision=fit_decision,
            fit_confidence=fit_confidence, fit_model_version=fit_model_version,
            profile_version=profile_version,
            application_priority_score=application_priority_score,
            application_priority=application_priority, jd_hash=jd_hash,
            jd_fetched_at=jd_fetched_at, fit_audit=fit_audit,
        )

    def apply_queue(self, limit: int | None = None,
                    statuses: tuple[str, ...] = ("staged", "prefilled")):
        """Roles awaiting pre-fill/submit for the requested ``statuses``.

        The broad default preserves the durable review queue used by reporting
        and outcome reconciliation. The browser pre-fill worker deliberately
        requests only ``("staged",)`` so already-prefilled, high-scoring roles
        cannot consume every limited batch and starve new roles indefinitely.
        """
        statuses = tuple(statuses)
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        q = ("SELECT id, company, role, url, fit_score, status, staged_at "
             f"FROM applications WHERE status IN ({placeholders}) "
             "ORDER BY fit_score DESC, staged_at ASC")
        params: list[object] = list(statuses)
        if limit:
            q += f" LIMIT {int(limit)}"
        return self.conn.execute(q, params).fetchall()

    def mark_prefilled(self, app_id: str) -> None:
        """Role has been surfaced/pre-filled in Chrome and is awaiting the user's
        manual Submit. It remains in the durable broad apply queue until a
        confirmed mark_submitted() or an explicit drop, but the daily new-role
        worker will not automatically re-open it."""
        self.set_status(app_id, "prefilled")

    # ----- HM outreach (post-application, drafts-only) --------------------

    def eligible_for_outreach(self, limit: int | None = None):
        """Submitted, auto_stage applications that have no outreach row yet.

        Strict eligibility per the module spec: only fit_decision='auto_stage'
        roles that reached status='submitted' and are not already tracked in the
        outreach table. A LEFT JOIN keeps the query idempotent so a crash between
        eligibility and record_outreach re-processes cleanly."""
        q = ("SELECT a.id, a.company, a.role, a.url, a.fit_decision, a.submitted_at "
             "FROM applications a "
             "LEFT JOIN outreach o ON o.application_id = a.id "
             "WHERE a.status = 'submitted' AND a.fit_decision = 'auto_stage' "
             "AND o.id IS NULL "
             "ORDER BY a.submitted_at DESC")
        if limit:
            q += f" LIMIT {int(limit)}"
        return self.conn.execute(q).fetchall()

    def get_outreach(self, application_id: str):
        return self.conn.execute(
            "SELECT * FROM outreach WHERE id = ?", (application_id,)).fetchone()

    def has_outreach(self, application_id: str) -> bool:
        return self.get_outreach(application_id) is not None

    @staticmethod
    def person_key(name: str = "", company: str = "", linkedin_url: str = "") -> str:
        """Stable cross-role identity for suppression. LinkedIn URL wins; else
        normalized name + '|' + company."""
        if linkedin_url:
            return _normalize(linkedin_url).replace(" ", "")
        return _normalize(name) + "|" + _normalize(company)

    def record_outreach(self, application_id, *, company="", role="", job_url="",
                        person_name="", person_title="", person_key="",
                        apollo_person_id="", source="apollo", email="",
                        email_status="none", status="identified",
                        evidence_ids="", reason="", credits_spent=0) -> str:
        """Create the outreach row FIRST (durable), before any Gmail draft is made.
        Idempotent on the application id. `status` is the identify-phase outcome
        (identified | hm_ambiguous | no_verified_email | credit_hold | suppressed)."""
        if status not in ({"identified", "suppressed"} | OUTREACH_HOLD_STATUSES):
            raise IllegalTransition(f"outreach cannot be created in status {status!r}")
        self.conn.execute(
            "INSERT OR IGNORE INTO outreach "
            "(id, application_id, company, role, job_url, person_name, person_title, "
            "person_key, apollo_person_id, source, email, email_status, status, "
            "evidence_ids, reason, credits_spent) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (application_id, application_id, company, role, job_url, person_name,
             person_title, person_key, apollo_person_id, source, email, email_status,
             status, evidence_ids, reason, int(credits_spent)),
        )
        self.conn.commit()
        return application_id

    def _set_outreach(self, application_id: str, **cols) -> None:
        if not cols:
            return
        cols["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sets = ", ".join(f"{k} = ?" for k in cols)
        self.conn.execute(
            f"UPDATE outreach SET {sets} WHERE id = ?",
            (*cols.values(), application_id))
        self.conn.commit()

    def transition_outreach(self, application_id: str, new_status: str,
                            *, reason: str | None = None) -> None:
        """Validated status change. Rejects illegal transitions and refuses any
        move to 'sent' (that path is mark_outreach_sent only)."""
        row = self.get_outreach(application_id)
        if row is None:
            raise IllegalTransition(f"no outreach row for {application_id!r}")
        current = row["status"]
        if new_status == "sent":
            raise IllegalTransition(
                "'sent' is set only by mark_outreach_sent after reconciler confirmation")
        if new_status == current:
            return
        allowed = OUTREACH_TRANSITIONS.get(current, set())
        if new_status not in allowed:
            raise IllegalTransition(f"{current} -> {new_status} is not permitted")
        cols = {"status": new_status}
        if reason is not None:
            cols["reason"] = reason[:500]
        self._set_outreach(application_id, **cols)

    def attach_draft(self, application_id: str, draft_id: str,
                     evidence_ids: str = "") -> None:
        """Record a created Gmail draft and move identified/credit_hold -> drafted.
        Logs a 'draft' event for the shared daily cap. Call only after the Gmail
        draft actually exists (mark-after-persistence)."""
        self.transition_outreach(application_id, "drafted")
        cols = {"draft_id": draft_id,
                "drafted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if evidence_ids:
            cols["evidence_ids"] = evidence_ids
        self._set_outreach(application_id, **cols)
        self.log_outreach_event(application_id, "draft", detail=draft_id)

    def attach_bump_draft(self, application_id: str, draft_id: str) -> None:
        """Record a follow-up bump draft and move sent -> bumped."""
        self.transition_outreach(application_id, "bumped")
        self._set_outreach(
            application_id, bump_draft_id=draft_id,
            bumped_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.log_outreach_event(application_id, "bump_draft", detail=draft_id)

    def mark_outreach_sent(self, application_id: str) -> None:
        """The ONLY path to status='sent'. The inbox reconciler calls this after
        observing the outreach message in Sent. Requires current status in
        {drafted, bumped}."""
        row = self.get_outreach(application_id)
        if row is None:
            raise IllegalTransition(f"no outreach row for {application_id!r}")
        if row["status"] not in ("drafted", "bumped"):
            raise IllegalTransition(
                f"cannot mark sent from {row['status']}; draft must exist first")
        self._set_outreach(
            application_id, status="sent",
            sent_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.log_outreach_event(application_id, "send_observed")

    def mark_outreach_replied(self, application_id: str) -> None:
        """Reply observed by the reconciler: stop the ladder permanently and add
        the person to do-not-contact."""
        row = self.get_outreach(application_id)
        if row is None:
            return
        self._set_outreach(
            application_id, status="replied",
            replied_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if row["person_key"]:
            self.add_do_not_contact(row["person_key"], "replied")
        self.log_outreach_event(application_id, "reply_observed")

    def log_outreach_event(self, application_id: str, event_type: str, *,
                           credits_spent: int = 0, detail: str = "") -> None:
        row = self.get_outreach(application_id)
        self.conn.execute(
            "INSERT INTO outreach_events "
            "(outreach_id, application_id, event_type, credits_spent, detail) "
            "VALUES (?, ?, ?, ?, ?)",
            (application_id, application_id, event_type, int(credits_spent), detail[:300]))
        if credits_spent:
            new_total = (row["credits_spent"] if row else 0) + int(credits_spent)
            self._set_outreach(application_id, credits_spent=new_total)
        self.conn.commit()

    def drafts_created_today(self, day: str | None = None) -> int:
        """Shared daily counter across primary drafts and bumps, for the cap."""
        day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        row = self.conn.execute(
            "SELECT COUNT(*) n FROM outreach_events "
            "WHERE event_type IN ('draft', 'bump_draft') "
            "AND substr(created_at, 1, 10) = ?", (day,)).fetchone()
        return int(row["n"])

    def outreach_credits_spent(self) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(credits_spent), 0) n FROM outreach_events").fetchone()
        return int(row["n"])

    def is_do_not_contact(self, person_key: str) -> bool:
        if not person_key:
            return False
        return self.conn.execute(
            "SELECT 1 FROM outreach_do_not_contact WHERE person_key = ? LIMIT 1",
            (person_key,)).fetchone() is not None

    def add_do_not_contact(self, person_key: str, reason: str = "") -> None:
        if not person_key:
            return
        self.conn.execute(
            "INSERT OR IGNORE INTO outreach_do_not_contact (person_key, reason) "
            "VALUES (?, ?)", (person_key, reason[:200]))
        self.conn.commit()

    def prior_contact(self, person_key: str, exclude_application_id: str = ""):
        """Any existing outreach to this person on a DIFFERENT application that
        already progressed past identify (drafted/sent/bumped/replied). Used to
        block silent repeat contact across roles."""
        if not person_key:
            return []
        return self.conn.execute(
            "SELECT id, application_id, company, role, status FROM outreach "
            "WHERE person_key = ? AND id != ? "
            "AND status IN ('drafted', 'sent', 'bumped', 'replied')",
            (person_key, exclude_application_id)).fetchall()

    def outreach_awaiting_send(self):
        """Drafted rows whose send the reconciler should watch for in Sent."""
        return self.conn.execute(
            "SELECT id, application_id, company, person_name, draft_id, drafted_at "
            "FROM outreach WHERE status = 'drafted'").fetchall()

    def outreach_bump_candidates(self, before_iso: str):
        """Sent rows with no reply whose send is older than before_iso -> eligible
        for a single follow-up bump draft."""
        return self.conn.execute(
            "SELECT id, application_id, company, person_name, sent_at "
            "FROM outreach WHERE status = 'sent' AND sent_at IS NOT NULL "
            "AND sent_at <= ?", (before_iso,)).fetchall()

    def outreach_rows(self, statuses: tuple[str, ...] | None = None):
        """Reporting helper: all outreach rows, optionally filtered by status."""
        if statuses:
            ph = ",".join("?" for _ in statuses)
            return self.conn.execute(
                f"SELECT * FROM outreach WHERE status IN ({ph}) "
                "ORDER BY updated_at DESC", tuple(statuses)).fetchall()
        return self.conn.execute(
            "SELECT * FROM outreach ORDER BY updated_at DESC").fetchall()

    # ----- one-off migration ----------------------------------------------

    def migrate_scan_history(self, md_path: str) -> int:
        """Load existing scan-history.md table rows into seen_urls. Idempotent.
        Returns rows inserted. Parses `| date | company | role | url | action |`."""
        if not os.path.exists(md_path):
            return 0
        inserted = 0
        url_re = re.compile(r"https?://\S+")
        with open(md_path, "r", encoding="utf-8") as fh:
            for line in fh:
                if not line.lstrip().startswith("|"):
                    continue
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) < 5 or cells[0].lower() in ("date", "---", ""):
                    continue
                m = url_re.search(cells[3])
                if not m:
                    continue
                _, company, role, _, action = cells[0], cells[1], cells[2], cells[3], cells[4]
                before = self.conn.total_changes
                self.conn.execute(
                    "INSERT OR IGNORE INTO seen_urls (hash, url, company, role, action) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (compute_hash(m.group(0), role), m.group(0), company, role, action[:40]),
                )
                inserted += self.conn.total_changes - before
        self.conn.commit()
        return inserted


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    with Store() as s:
        if cmd == "migrate":
            md = os.path.join(_HERE, "..", "data", "scan-history.md")
            print(f"migrated {s.migrate_scan_history(md)} new rows from scan-history.md")
        elif cmd == "stats":
            seen = s.conn.execute("SELECT COUNT(*) n FROM seen_urls").fetchone()["n"]
            apps = s.conn.execute("SELECT COUNT(*) n FROM applications").fetchone()["n"]
            sub = s.conn.execute("SELECT COUNT(*) n FROM applications WHERE status='submitted'").fetchone()["n"]
            print(f"seen_urls={seen}  applications={apps}  submitted={sub}")
        else:
            print("usage: store.py [migrate|stats]")
