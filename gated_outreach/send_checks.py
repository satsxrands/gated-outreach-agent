"""Checks that run again immediately before each approved send.

A review can take days. An approval means "this was fine when it was read", not "this is
still fine to send", so every gate that ran at draft time runs again here.
"""
import hashlib
from datetime import datetime, timedelta
from typing import Callable, Optional

from .enrichers import closes_at

MAX_RUN_AGE = timedelta(days=7)        # a run older than this never sends
# Every quoted item must still be open this long after the send, or the email advertises
# something the reader can no longer act on (review adds days between draft and send).
MIN_OPEN_AT_SEND = timedelta(days=2)
# A STOP older than this may not be on the list yet. 23h, not Resend's 24h idempotency
# window, so an hour of margin keeps clock skew from letting a retry outlive the dedupe.
MAX_INGEST_AGE = timedelta(hours=23)


def content_hash(subject: str, body: str) -> str:
    return hashlib.sha256(f"{subject}\n\n{body}".encode("utf-8")).hexdigest()


def final_text(draft: dict, decision: dict) -> tuple:
    if decision.get("action") == "edit":
        return decision["subject"], decision["body"]
    return draft["subject"], draft["body"]


def _quoted_item_closing(draft: dict, now: datetime) -> bool:
    """True if any item the draft quotes closes within MIN_OPEN_AT_SEND, or its date is
    unreadable."""
    for raw in draft.get("item_closes") or []:
        at = closes_at(raw)
        if at is None or at < now + MIN_OPEN_AT_SEND:
            return True
    return False


def send_blocker(draft: dict, decision: Optional[dict], *, run_created_at: datetime,
                 replies_ingested_at: Optional[datetime], now: datetime,
                 is_suppressed: Callable[[str], bool],
                 already_contacted: Callable[[str], bool]) -> Optional[str]:
    """The reason this draft must not be sent now, or None if it may be sent."""
    if decision is None:
        return "no_decision"
    action = decision.get("action")
    if action == "reject":
        return "rejected"
    if action not in ("approve", "edit"):
        return "invalid_decision"
    subject, body = final_text(draft, decision)
    if action == "edit" and (not subject.strip() or not body.strip()):
        return "empty_edit"
    if decision.get("reviewed_sha256") != content_hash(subject, body):
        return "content_changed_after_review"
    if now - run_created_at > MAX_RUN_AGE:
        return "run_expired"
    if _quoted_item_closing(draft, now):
        return "quoted_item_closing"
    if replies_ingested_at is None or now - replies_ingested_at > MAX_INGEST_AGE:
        return "replies_not_ingested_recently"
    if is_suppressed(draft["email"]):
        return "suppressed"
    if already_contacted(draft["email"]):
        return "already_contacted"
    return None
