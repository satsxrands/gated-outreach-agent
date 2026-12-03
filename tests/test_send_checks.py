from datetime import timedelta

import pytest

from support import NOW
from gated_outreach.send_checks import MAX_INGEST_AGE, MAX_RUN_AGE, content_hash, send_blocker

DRAFT = {"place_id": "p1", "email": "info@p1.example.org", "subject": "S", "body": "B", "item_closes": []}
APPROVE = {"action": "approve", "reviewed_sha256": content_hash("S", "B")}


def blocker(decision=APPROVE, draft=DRAFT, *, created=NOW, ingested=NOW, now=NOW, suppressed=False, contacted=False):
    return send_blocker(draft, decision, run_created_at=created, replies_ingested_at=ingested, now=now,
                        is_suppressed=lambda e: suppressed, already_contacted=lambda e: contacted)


def test_a_fresh_approved_draft_may_send():
    assert blocker() is None


@pytest.mark.parametrize("decision,reason", [
    (None, "no_decision"),
    ({"action": "reject"}, "rejected"),
    ({"action": "maybe"}, "invalid_decision"),
    ({"action": "approve", "reviewed_sha256": "wrong"}, "content_changed_after_review"),
])
def test_decisions_that_do_not_send(decision, reason):
    assert blocker(decision) == reason


def test_an_edit_must_carry_the_hash_of_the_edited_text():
    edit = {"action": "edit", "subject": "S2", "body": "B2", "reviewed_sha256": content_hash("S2", "B2")}
    assert blocker(edit) is None
    assert blocker({**edit, "reviewed_sha256": content_hash("S", "B")}) == "content_changed_after_review"
    assert blocker({"action": "edit", "subject": " ", "body": "B", "reviewed_sha256": "x"}) == "empty_edit"


def test_a_run_older_than_seven_days_never_sends():
    assert blocker(now=NOW + MAX_RUN_AGE + timedelta(seconds=1), ingested=NOW + MAX_RUN_AGE) == "run_expired"
    assert blocker(now=NOW + MAX_RUN_AGE, ingested=NOW + MAX_RUN_AGE) is None


def test_replies_must_have_been_read_recently():
    assert blocker(ingested=None) == "replies_not_ingested_recently"
    assert blocker(ingested=NOW - MAX_INGEST_AGE - timedelta(seconds=1)) == "replies_not_ingested_recently"
    assert blocker(ingested=NOW - MAX_INGEST_AGE) is None


def test_suppressed_and_already_contacted_never_send():
    assert blocker(suppressed=True) == "suppressed"
    assert blocker(contacted=True) == "already_contacted"


def test_a_quoted_item_closing_soon_or_unreadable_blocks_the_send():
    soon = {**DRAFT, "item_closes": [(NOW + timedelta(hours=30)).isoformat()]}
    later = {**DRAFT, "item_closes": [(NOW + timedelta(days=5)).isoformat()]}
    bad = {**DRAFT, "item_closes": ["soonish"]}
    assert blocker(draft=soon) == "quoted_item_closing"
    assert blocker(draft=bad) == "quoted_item_closing"
    assert blocker(draft=later) is None
