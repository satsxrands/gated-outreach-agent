"""The runner end to end with a real SQLite checkpoint and a LocalStore: pause at review,
review, resume, and every guard that stops a wrong send."""
from datetime import timedelta

import pytest

from support import NOW, RUN, World
from gated_outreach import runner
from gated_outreach.send_graph import summarize
from gated_outreach.store import LocalStore


@pytest.fixture
def store(tmp_path):
    return LocalStore(tmp_path / "state")


def start(world, store, run_id=RUN, limit=10):
    return runner.start_run(run_id, limit=limit, deps=world.deps(), store=store, push_leads=lambda: None,
                            now=lambda: world.clock)


def review(world, store, run_id=RUN, ask=None):
    return runner.review_run(run_id, store=store, now=lambda: world.clock, ask=ask,
                             ingest=lambda: {"counts": {"STOP": 0, "RESUME": 0, "OTHER": 0}})


def resume(world, store, run_id=RUN):
    return runner.resume_run(run_id, deps=world.deps(), store=store, push_leads=lambda: None, owner="test")


def finished(store, world, run_id=RUN):
    path = runner.CHECKPOINT_DIR / "inspect.db"
    runner.clear_local(path)
    store.pull(runner.checkpoint_object(run_id), path)
    app, conn = runner.open_app(None, path)
    try:
        return app.get_state(runner.thread(run_id)).values
    finally:
        conn.close()


def test_start_pauses_for_review_and_sends_nothing(store):
    world = World()
    assert start(world, store) == 0
    assert world.sent == [] and store.read_json(runner.decisions_object(RUN)) == (None, 0)


def test_full_cycle_review_then_resume_sends_every_gate_approved_draft(store):
    world = World()
    start(world, store)
    assert review(world, store) == 0
    assert resume(world, store) == 0
    assert world.sent == [f"{RUN}:p0", f"{RUN}:p1", f"{RUN}:p2"]
    assert summarize(finished(store, world))["sent"] == 3


def test_resume_without_a_review_sends_nothing(store):
    world = World()
    start(world, store)
    assert resume(world, store) == 1 and world.sent == []


def test_unchecked_drafts_are_rejected_by_the_gate_and_never_sent(store):
    world = World(guard=False)
    start(world, store)
    review(world, store)
    decisions, _ = store.read_json(runner.decisions_object(RUN))
    assert all(d["action"] == "reject" and "unchecked" in d["reason"] for d in decisions["decisions"].values())
    resume(world, store)
    assert world.sent == []


def test_a_person_can_reject_but_not_approve_what_the_gate_rejected(store):
    world = World()
    start(world, store)
    review(world, store, ask=lambda d: "y" if d["place_id"] == "p0" else "n")
    resume(world, store)
    assert world.sent == [f"{RUN}:p0"]


def test_review_never_overwrites_an_existing_decisions_file(store):
    world = World()
    start(world, store)
    review(world, store)
    first, _ = store.read_json(runner.decisions_object(RUN))
    world.clock += timedelta(hours=1)
    review(world, store)
    assert store.read_json(runner.decisions_object(RUN))[0] == first


def test_a_run_reviewed_and_then_left_for_eight_days_never_sends(store):
    world = World()
    start(world, store)
    review(world, store)
    world.clock += timedelta(days=8)
    resume(world, store)
    assert world.sent == []


def test_a_resumed_run_does_not_send_twice(store):
    world = World()
    start(world, store)
    review(world, store)
    resume(world, store)
    resume(world, store)
    assert len(world.sent) == 3


def test_failed_sends_are_retried_with_the_same_idempotency_keys(store):
    world = World(n=2)
    world.fail_on = {"p1"}
    start(world, store)
    review(world, store)
    assert resume(world, store) == 1
    world.fail_on = set()
    assert resume(world, store) == 0
    assert world.sent == [f"{RUN}:p0", f"{RUN}:p1"]


def test_a_second_start_while_waiting_does_nothing(store):
    world = World()
    start(world, store)
    drafted = world.drafted
    assert start(world, store) == 0 and world.drafted == drafted


def test_a_held_lock_blocks_a_concurrent_resume(store):
    from gated_outreach.gcs_state import LockHeld
    world = World()
    start(world, store)
    review(world, store)
    store.acquire_lock(runner.lock_object(RUN), "someone else")
    with pytest.raises(LockHeld):
        resume(world, store)
    assert world.sent == []


@pytest.mark.parametrize("run_id,live,test,blocked", [
    ("studio-2030-01-07", True, "", False), ("studio-2030-01-07-dry", False, "", False),
    ("studio-2030-01-07", False, "", True),     # a live run resumed dry would consume its drafts
    ("studio-2030-01-07-dry", True, "", True),  # a dry run must never go out for real
    ("studio-2030-01-07-test", True, "me@example.org", False),
    ("studio-2030-01-07", True, "me@example.org", True),
])
def test_resume_guard(run_id, live, test, blocked):
    assert bool(runner.resume_guard(run_id, live=live, test_recipient=test)) is blocked


@pytest.mark.parametrize("run_id,live,test,blocked", [
    ("studio-2030-01-07", True, "", False), ("studio-2030-01-07-dry", False, "", False),
    ("studio-2030-01-07", False, "", True), ("studio-2030-01-07-dry", True, "", True),
])
def test_start_guard(run_id, live, test, blocked):
    assert bool(runner.start_guard(run_id, live=live, test_recipient=test)) is blocked


def test_default_run_id_carries_the_dry_and_test_suffixes():
    assert runner.default_run_id("studio", NOW) == "studio-2030-01-07"
    assert runner.default_run_id("studio", NOW, dry_run=True) == "studio-2030-01-07-dry"
    assert runner.default_run_id("studio", NOW, test=True, dry_run=True) == "studio-2030-01-07-test-dry"


def test_latest_reviewed_run_picks_the_newest_young_live_run_only():
    names = ["runs/studio-2030-01-01/decisions.json", "runs/studio-2030-01-05/decisions.json",
             "runs/studio-2030-01-06-dry/decisions.json", "runs/studio-2030-01-06-test/decisions.json",
             "runs/other-2030-01-06/decisions.json", "runs/studio-2030-01-07/checkpoints.db",
             "runs/studio-2030-01-09/decisions.json"]            # the last is dated in the future
    assert runner.latest_reviewed_run(names, "studio", NOW) == "studio-2030-01-05"
    assert runner.latest_reviewed_run(names[:1], "studio", NOW) == "studio-2030-01-01"
    assert runner.latest_reviewed_run(names[:1], "studio", NOW + timedelta(days=8)) is None
    assert runner.latest_reviewed_run([], "studio", NOW) is None
