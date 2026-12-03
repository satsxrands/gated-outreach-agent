"""Tracker: the SQLite state. Leads, the suppression list, processed replies, and a cache
of Google Places answers.

Rules that live here, in code: an address on do_not_contact is never emailed (any campaign),
a STOP is actioned exactly once in one transaction with its processed marker, and an
opt-in newer than a STOP is never undone by re-reading the old STOP.
"""
import json
import os
import sqlite3
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

DB_PATH = Path(os.environ.get("OUTREACH_DB", "outreach.db"))


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS leads (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                place_id        TEXT UNIQUE,
                name            TEXT,
                category        TEXT,
                suburb          TEXT,
                address         TEXT,
                phone           TEXT,
                website         TEXT,
                web_status      TEXT,
                rating          REAL,
                reviews         INTEGER,
                gaps            TEXT,      -- JSON list
                score           INTEGER,
                status          TEXT DEFAULT 'new',
                -- new, emailed, replied, or a gated status (no_email, freemail_only, ...)
                email_sent_at   TEXT,
                contact_email   TEXT,      -- the address we emailed, normalised
                campaign        TEXT,
                created_at      TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS do_not_contact (
                email      TEXT PRIMARY KEY,   -- normalised address
                reason     TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        # One row per inbound reply already actioned, so re-reading the inbox never
        # actions the same STOP twice.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS processed_replies (
                message_key  TEXT PRIMARY KEY,
                email        TEXT,
                intent       TEXT,
                message_date TEXT,
                outcome      TEXT,
                processed_at TEXT
            )
        """)
        # When an address last opted back in. A STOP dated before this is the one the
        # opt-in answered, and must never re-suppress the address.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS opt_ins (
                email       TEXT PRIMARY KEY,
                opted_in_at TEXT
            )
        """)


_PLACES_CACHE_DDL = """
    CREATE TABLE IF NOT EXISTS places_search_cache (
        request_key TEXT PRIMARY KEY,   -- sha256 of the exact Places request
        searched_at TEXT NOT NULL,      -- ISO-8601, timezone-aware UTC
        places      BLOB NOT NULL       -- zlib-compressed JSON list, the answer as received
    )
"""


def get_places_answer(request_key: str):
    """(searched_at, places) for a stored Places answer, or None. Google bills every
    search and the same circle and type returns the same answer, so each answer is
    kept and replayed until it is old. A missing table or unreadable row is a miss."""
    try:
        with _conn() as conn:
            row = conn.execute("SELECT searched_at, places FROM places_search_cache "
                               "WHERE request_key = ?", (request_key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        return (datetime.fromisoformat(row["searched_at"]), json.loads(zlib.decompress(row["places"])))
    except (zlib.error, ValueError, TypeError):
        return None


def save_places_answer(request_key: str, places: list, searched_at: datetime) -> None:
    blob = zlib.compress(json.dumps(places, separators=(",", ":")).encode())
    with _conn() as conn:
        conn.execute(_PLACES_CACHE_DDL)
        conn.execute("INSERT OR REPLACE INTO places_search_cache (request_key, searched_at, places) "
                     "VALUES (?, ?, ?)", (request_key, searched_at.isoformat(), blob))


def upsert_lead(lead: dict, campaign: str) -> bool:
    """Insert a new lead. True if inserted, False if it already exists."""
    with _conn() as conn:
        if conn.execute("SELECT id FROM leads WHERE place_id = ?", (lead["place_id"],)).fetchone():
            return False
        conn.execute("""
            INSERT INTO leads (place_id, name, category, suburb, address, phone, website,
                               web_status, rating, reviews, gaps, score, campaign)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (lead["place_id"], lead["name"], lead["category"], lead.get("suburb", ""),
              lead.get("address", ""), lead.get("phone", ""), lead.get("website", ""),
              lead.get("web_status", ""), lead.get("rating"), lead.get("reviews"),
              json.dumps(lead.get("gaps", [])), lead.get("score", 0), campaign))
        return True


def norm_email(email: Optional[str]) -> str:
    return (email or "").strip().lower()


def mark_emailed(place_id: str, contact_email: str) -> None:
    with _conn() as conn:
        conn.execute("UPDATE leads SET status='emailed', email_sent_at=?, contact_email=? WHERE place_id=?",
                     (datetime.now(timezone.utc).isoformat(), norm_email(contact_email), place_id))


GATED_STATUSES = ("no_email", "freemail_only", "suppressed", "duplicate_email")


def mark_gated(place_id: str, status: str) -> None:
    """Move a lead that failed a send gate out of the `new` queue. Only ever downgrades
    `new`: a lead already emailed or replied keeps its status."""
    if status not in GATED_STATUSES:
        raise ValueError(f"not a gated status: {status!r}")
    with _conn() as conn:
        conn.execute("UPDATE leads SET status=? WHERE place_id=? AND (status IS NULL OR status='new')",
                     (status, place_id))


def get_leads(status: Optional[str] = None, min_score: int = 0, campaign: Optional[str] = None) -> List[dict]:
    clauses, params = ["score>=?"], [min_score]
    if status:
        clauses.append("status=?"); params.append(status)
    if campaign:
        clauses.append("campaign=?"); params.append(campaign)
    with _conn() as conn:
        rows = conn.execute(f"SELECT * FROM leads WHERE {' AND '.join(clauses)} ORDER BY score DESC",
                            tuple(params)).fetchall()
    leads = [dict(r) for r in rows]
    for lead in leads:
        if isinstance(lead.get("gaps"), str):
            lead["gaps"] = json.loads(lead["gaps"])
    return leads


def already_contacted(place_id: str) -> bool:
    with _conn() as conn:
        row = conn.execute("SELECT status FROM leads WHERE place_id=?", (place_id,)).fetchone()
    return bool(row) and row["status"] in ("emailed", "replied")


def email_already_contacted(email: Optional[str], campaign: Optional[str] = None) -> bool:
    """True if this address was already emailed in a prior run. Catches the same business
    inbox surfacing under a different place id."""
    key = norm_email(email)
    if not key:
        return False
    clauses, params = ["contact_email = ?", "email_sent_at IS NOT NULL"], [key]
    if campaign:
        clauses.append("campaign = ?"); params.append(campaign)
    with _conn() as conn:
        return conn.execute(f"SELECT 1 FROM leads WHERE {' AND '.join(clauses)} LIMIT 1",
                            tuple(params)).fetchone() is not None


def print_summary() -> None:
    with _conn() as conn:
        rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM leads GROUP BY status ORDER BY cnt DESC").fetchall()
    print("\n[tracker] lead summary")
    for r in rows:
        print(f"  {r['status']:15} {r['cnt']}")
    print(f"  {'TOTAL':15} {sum(r['cnt'] for r in rows)}\n")


# ---- suppression -------------------------------------------------------------

def suppress_email(email: Optional[str], reason: str = "") -> bool:
    """Add an address to the global do-not-contact list. True if newly added."""
    key = norm_email(email)
    if not key:
        return False
    with _conn() as conn:
        return conn.execute("INSERT OR IGNORE INTO do_not_contact (email, reason) VALUES (?, ?)",
                            (key, reason)).rowcount > 0


def is_suppressed(email: Optional[str]) -> bool:
    key = norm_email(email)
    if not key:
        return False
    with _conn() as conn:
        return conn.execute("SELECT 1 FROM do_not_contact WHERE email = ? LIMIT 1", (key,)).fetchone() is not None


def list_suppressed() -> List[dict]:
    with _conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT email, reason, created_at FROM do_not_contact ORDER BY created_at DESC").fetchall()]


def unsuppress_email(email: Optional[str], at: Optional[datetime] = None) -> bool:
    """Opt an address back in. True if removed. Records when, so an older STOP that is
    re-read from the inbox cannot undo the opt-in."""
    key = norm_email(email)
    if not key:
        return False
    when = (at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with _conn() as conn:
        removed = conn.execute("DELETE FROM do_not_contact WHERE email = ?", (key,)).rowcount > 0
        if removed:
            conn.execute("INSERT OR REPLACE INTO opt_ins (email, opted_in_at) VALUES (?, ?)", (key, when))
        return removed


def reply_processed(message_key: str) -> bool:
    with _conn() as conn:
        return conn.execute("SELECT 1 FROM processed_replies WHERE message_key = ? LIMIT 1",
                            (message_key,)).fetchone() is not None


def apply_stop(email: Optional[str], *, message_key: str, message_date: Optional[datetime], reason: str = "") -> str:
    """Action one STOP reply exactly once, in ONE transaction with its processed marker.

    Returns "already_processed", "superseded_by_optin", "suppressed", "already_suppressed"
    or "no_address". A STOP whose date cannot be read counts as newer than any opt-in (it
    suppresses): wrongly keeping someone off the list is recoverable, emailing a STOP is not.
    """
    key = norm_email(email)
    now = datetime.now(timezone.utc).isoformat()
    with _conn() as conn:  # one transaction: commit or roll back together
        if conn.execute("SELECT 1 FROM processed_replies WHERE message_key = ?", (message_key,)).fetchone():
            return "already_processed"
        opt_in = conn.execute("SELECT opted_in_at FROM opt_ins WHERE email = ?", (key,)).fetchone() if key else None
        if not key:
            outcome = "no_address"
        elif opt_in and message_date is not None and message_date <= datetime.fromisoformat(opt_in["opted_in_at"]):
            outcome = "superseded_by_optin"
        else:
            cur = conn.execute("INSERT OR IGNORE INTO do_not_contact (email, reason) VALUES (?, ?)", (key, reason))
            outcome = "suppressed" if cur.rowcount > 0 else "already_suppressed"
        conn.execute("INSERT INTO processed_replies (message_key, email, intent, message_date, outcome, processed_at) "
                     "VALUES (?, ?, 'STOP', ?, ?, ?)",
                     (message_key, key, message_date.isoformat() if message_date else None, outcome, now))
        return outcome
