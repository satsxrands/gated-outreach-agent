from datetime import timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from support import NOW, RUN, World, approve_all
from gated_outreach.send_graph import (MAX_CONSECUTIVE_FAILURES, build_graph, initial_state, summarize,
                                       validate_resume_payload, waiting_for_review)

CFG = {"configurable": {"thread_id": RUN}}


def start(world, limit=10):
    app = build_graph(world.deps(), MemorySaver())
    app.invoke(initial_state(RUN, limit=limit, created_at=NOW), CFG)
    return app


def results(app):
    return app.get_state(CFG).values["results"]


def test_the_graph_pauses_at_review_and_sends_nothing_before_it():
    world = World()
    app = start(world)
    assert waiting_for_review(app.get_state(CFG))
    assert world.sent == [] and world.notified == 1 and world.drafted == 3


def test_an_approved_run_sends_one_email_per_draft_with_idempotency_keys():
    world = World()
    app = start(world)
    app.invoke(Command(resume=approve_all(app.get_state(CFG).values, NOW)), CFG)
    assert world.sent == [f"{RUN}:p0", f"{RUN}:p1", f"{RUN}:p2"]
    assert summarize(app.get_state(CFG).values)["sent"] == 3
    assert [m[0] for m in world.marked] == ["p0", "p1", "p2"]


def test_undecided_and_rejected_drafts_are_skipped_never_sent():
    world = World()
    app = start(world)
    payload = approve_all(app.get_state(CFG).values, NOW)
    payload["decisions"]["p0"] = {"action": "reject"}
    del payload["decisions"]["p1"]
    app.invoke(Command(resume=payload), CFG)
    assert world.sent == [f"{RUN}:p2"]
    assert results(app)["p0"]["reason"] == "rejected" and results(app)["p1"]["reason"] == "no_decision"


def test_an_address_suppressed_during_the_review_is_not_emailed():
    world = World()
    app = start(world)
    world.suppressed.add(world.email("p1"))
    app.invoke(Command(resume=approve_all(app.get_state(CFG).values, NOW)), CFG)
    assert f"{RUN}:p1" not in world.sent and results(app)["p1"]["reason"] == "suppressed"


def test_a_stale_review_never_sends():
    world = World()
    app = start(world)
    world.clock = NOW + timedelta(days=8)
    payload = approve_all(app.get_state(CFG).values, world.clock)
    app.invoke(Command(resume=payload), CFG)
    assert world.sent == [] and summarize(app.get_state(CFG).values)["skipped"] == {"run_expired": 3}


def test_replies_not_read_means_nothing_sends():
    world = World()
    app = start(world)
    payload = approve_all(app.get_state(CFG).values, NOW)
    payload["replies_ingested_at"] = None
    app.invoke(Command(resume=payload), CFG)
    assert world.sent == []


def test_an_edit_that_breaks_a_rule_is_stopped_by_the_send_time_guard():
    world = World()
    app = start(world)
    payload = approve_all(app.get_state(CFG).values, NOW)
    from gated_outreach.send_checks import content_hash
    bad_body = "Hi there,\n\nBuy now at https://evil.example.net\n\nBye\n--\nno opt-out here"
    payload["decisions"]["p0"] = {"action": "edit", "subject": "S", "body": bad_body,
                                  "reviewed_sha256": content_hash("S", bad_body)}
    app.invoke(Command(resume=payload), CFG)
    assert results(app)["p0"] == {"status": "skipped", "reason": "content_guard"}
    assert f"{RUN}:p0" not in world.sent and f"{RUN}:p1" in world.sent


def test_a_draft_the_guard_never_checked_has_no_guard_key():
    world = World(guard=False)
    app = start(world)
    assert all("guard" not in d for d in app.get_state(CFG).values["drafts"])


def test_three_consecutive_failures_abort_the_run():
    world = World(n=5)
    world.fail_on = {f"p{i}" for i in range(5)}
    app = start(world)
    app.invoke(Command(resume=approve_all(app.get_state(CFG).values, NOW)), CFG)
    summary = summarize(app.get_state(CFG).values)
    assert summary["failed"] == MAX_CONSECUTIVE_FAILURES and summary["not_attempted"] == 2
    assert "consecutive send failures" in summary["aborted"]


def test_a_bad_resume_payload_does_not_crash_or_send():
    world = World()
    app = start(world)
    app.invoke(Command(resume={"decisions": "nope"}), CFG)
    assert waiting_for_review(app.get_state(CFG)) and world.sent == []
    app.invoke(Command(resume=approve_all(app.get_state(CFG).values, NOW)), CFG)
    assert len(world.sent) == 3


@pytest.mark.parametrize("payload,fragment", [
    ([], "dict"), ({"decisions": {}}, "replies_ingested_at"),
    ({"decisions": {}, "replies_ingested_at": "2030-01-07T06:00:00"}, "timezone-aware"),
    ({"decisions": {"p": {"action": "edit"}}, "replies_ingested_at": None}, "edit decision"),
])
def test_validate_resume_payload(payload, fragment):
    assert fragment in validate_resume_payload(payload)


def test_no_candidates_finishes_without_a_review():
    world = World(n=0)
    app = start(world)
    assert not waiting_for_review(app.get_state(CFG)) and world.notified == 0
