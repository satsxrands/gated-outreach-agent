"""Run orchestration around the send graph, with state kept in a store.

  start_run   weekly: scout, gate, draft, pause for review, exit 0
  review_run  decide each draft (the gate, or a person), stamp that replies were read
  resume_run  send the approved drafts, one checkpoint per email

State lives in a store (a local directory, or a GCS bucket), never only in the process:
  runs/<run_id>/checkpoints.db   LangGraph checkpoint (a backup SNAPSHOT, see _snapshot)
  runs/<run_id>/decisions.json   written by the review
  locks/<run_id>                 held for the length of one resume
"""
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from . import gate
from .gcs_state import StaleObject
from .send_graph import (Deps, build_graph, exit_code, initial_state, summarize, validate_resume_payload,
                         waiting_for_review)

CHECKPOINT_DIR = Path("runs")
MAX_RUN_AGE = timedelta(days=7)   # send_checks.MAX_RUN_AGE: an older run never sends


_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def safe_run_id(run_id: str) -> str:
    """A run id becomes part of local paths and store names, so it may hold only letters,
    digits, dot, dash and underscore, must not start with a dot and cannot contain '..'."""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id) or ".." in run_id:
        raise ValueError(f"invalid run id: {run_id!r}")
    return run_id


def checkpoint_object(run_id: str) -> str:
    return f"runs/{safe_run_id(run_id)}/checkpoints.db"


def decisions_object(run_id: str) -> str:
    return f"runs/{safe_run_id(run_id)}/decisions.json"


def lock_object(run_id: str) -> str:
    return f"locks/{safe_run_id(run_id)}"


def thread(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}}


def local_checkpoint(run_id: str) -> Path:
    return CHECKPOINT_DIR / f"{safe_run_id(run_id)}.db"


def default_run_id(campaign: str, now: datetime, *, dry_run: bool = False, test: bool = False) -> str:
    return f"{campaign}-{now.astimezone(timezone.utc).date().isoformat()}" + ("-test" if test else "") + ("-dry" if dry_run else "")


def start_guard(run_id: str, *, live: bool, test_recipient: str) -> Optional[str]:
    """Why this run must not be started under this id, or None. An explicit run id must
    carry the same -dry and -test suffixes resume_guard will later check, or a dry run
    started under a plain id could be resumed LIVE."""
    if run_id.endswith("-dry") != (not live):
        return f"{run_id} must end in -dry when dry-running, and must not otherwise"
    if ("-test" in run_id) != bool(test_recipient):
        return "a -test run must be drafted with OUTREACH_TEST_RECIPIENT set, and only a -test run may be"
    return None


def resume_guard(run_id: str, *, live: bool, test_recipient: str) -> Optional[str]:
    """Why this resume must not run, or None. A dry run's drafts must never go out for
    real, and test-recipient mode must match the run it was started in."""
    if live and run_id.endswith("-dry"):
        return f"{run_id} was drafted as a dry run; it can only be resumed with DRY_RUN=1"
    if not live and not run_id.endswith("-dry"):
        # A dry resume of a live run would record every approved draft as "sent", consuming
        # the reviewed batch while nothing went out.
        return f"{run_id} is a live run; resuming it with DRY_RUN=1 would consume its reviewed drafts"
    if ("-test" in run_id) != bool(test_recipient):
        return "a -test run must be resumed with OUTREACH_TEST_RECIPIENT set, and only a -test run may be"
    return None


_DECISIONS_NAME = re.compile(r"^runs/((?P<campaign>[a-z0-9]+)-(?P<date>\d{4}-\d{2}-\d{2}))/decisions\.json$")


def latest_reviewed_run(names, campaign: str, now: datetime) -> Optional[str]:
    """The newest LIVE run of `campaign` that has a review on file and is young enough to
    send, or None. Only plain <campaign>-<date> ids qualify, so a -dry or -test run is never
    picked up by a schedule and a scheduled send is always a real one."""
    today, best = now.astimezone(timezone.utc).date(), None
    for name in names:
        m = _DECISIONS_NAME.match(name)
        if not m or m.group("campaign") != campaign:
            continue
        try:
            run_date = date.fromisoformat(m.group("date"))
        except ValueError:
            continue
        if today - run_date > MAX_RUN_AGE or run_date > today:
            continue
        if best is None or run_date > best[0]:
            best = (run_date, m.group(1))
    return best[1] if best else None


def clear_local(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def open_app(deps: Optional[Deps], path: Path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    return build_graph(deps, SqliteSaver(conn)), conn


def _snapshot(conn: sqlite3.Connection, run_id: str) -> Path:
    """SqliteSaver runs SQLite in WAL mode, so recent checkpoints live in the -wal file and
    a plain copy of the .db holds none of them. The backup API writes one self-contained
    database that includes the WAL."""
    snap = CHECKPOINT_DIR / f"{safe_run_id(run_id)}.snapshot.db"
    clear_local(snap)
    with closing(sqlite3.connect(str(snap))) as dst:
        conn.backup(dst)
    return snap


class _Persister:
    def __init__(self, store, run_id, conn, generation, push_leads):
        self.store, self.run_id, self.conn = store, run_id, conn
        self.generation, self.push_leads = generation, push_leads

    def __call__(self):
        # Checkpoint FIRST: if the lead-database push then fails, the step's `sent` result is
        # already in the store, and nothing is lost.
        self.generation = self.store.push(checkpoint_object(self.run_id), _snapshot(self.conn, self.run_id),
                                          self.generation)
        self.push_leads()


def _drive(app, graph_input, cfg, persist) -> None:
    persisting = False
    try:
        # durability="sync": the default writes checkpoints on a background thread, so
        # persist() could back up the DB before the step it should capture has landed.
        for _ in app.stream(graph_input, cfg, stream_mode="updates", durability="sync"):
            persisting = True
            persist()
            persisting = False
    except StaleObject:
        raise
    except Exception:
        if not persisting:
            persist()   # keep every step that completed before the crash
        raise           # ...but if persist() itself failed, a second try just fails again


def _reopen_failed(app, cfg) -> None:
    values = app.get_state(cfg).values
    kept = {pid: r for pid, r in values["results"].items() if r["status"] != "failed"}
    app.update_state(cfg, {"results": kept, "aborted": "", "consecutive_failures": 0}, as_node="review")


def _print_summary(s: dict) -> None:
    print(f"[runner] {s['run_id']}: sent {s['sent']}, failed {s['failed']}, "
          f"not attempted {s['not_attempted']}, of {s['drafts']} draft(s)")
    for reason, count in sorted(s["skipped"].items()):
        print(f"[runner]   skipped {count}: {reason}")
    if s["aborted"]:
        print(f"[runner] ABORTED: {s['aborted']}")


def start_run(run_id: str, *, limit: int, deps: Deps, store, push_leads: Callable[[], None], now: Callable[[], datetime]) -> int:
    path = local_checkpoint(run_id)
    clear_local(path)
    generation = store.pull(checkpoint_object(run_id), path)
    app, conn = open_app(deps, path)
    with closing(conn):
        cfg = thread(run_id)
        snap = app.get_state(cfg)
        persist = _Persister(store, run_id, conn, generation, push_leads)
        if not snap.values:
            _drive(app, initial_state(run_id, limit=limit, created_at=now()), cfg, persist)
        elif waiting_for_review(snap):
            print(f"[runner] {run_id} is already waiting for review. Nothing to do.")
            return 0
        elif snap.next and snap.next[0] in ("scout", "gate", "draft", "notify"):
            print(f"[runner] {run_id} stopped before {snap.next[0]}; continuing it.")
            _drive(app, None, cfg, persist)
        elif snap.next:
            # A start holds no lock and never looks at decisions, so it must never continue
            # a run stopped at or past `review`.
            print(f"[runner] {run_id} stopped at {snap.next[0]}, past review; send with: gated-outreach resume {run_id}")
            return 1
        else:
            print(f"[runner] {run_id} already finished; refusing to start it again.")
            return 1
        after = app.get_state(cfg)
        if waiting_for_review(after):
            print(f"[runner] {run_id}: {len(after.values['drafts'])} draft(s) waiting for review. Nothing was sent.")
            print(f"[runner] next: gated-outreach review {run_id}")
        else:
            print(f"[runner] {run_id}: no drafts; finished without a review.")
        return 0


def review_run(run_id: str, *, store, now: Callable[[], datetime], ingest: Callable[[], dict],
               ask: Optional[Callable[[dict], str]] = None) -> int:
    """Write decisions.json for a run that is paused at review. Never overwrites one.

    `ingest()` reads the inbox and suppresses every STOP (strict: it raises if it cannot
    classify), and runs BEFORE the stamp, so `replies_ingested_at` is only ever set after a
    complete read. Each draft is decided by the gate; if `ask` is given a person answers
    "y" or anything else for each draft, and a person can only approve what they read: the
    send step still re-checks the text.
    """
    path = CHECKPOINT_DIR / f"review-{safe_run_id(run_id)}.db"
    clear_local(path)
    if store.pull(checkpoint_object(run_id), path) == 0:
        print(f"[runner] review: no checkpoint for {run_id}")
        return 1
    app, conn = open_app(None, path)
    with closing(conn):
        snap = app.get_state(thread(run_id))
    clear_local(path)
    if not waiting_for_review(snap):
        print(f"[runner] review: {run_id} is not waiting for review; nothing decided.")
        return 0
    report = ingest()
    print(f"[runner] replies read: {report['counts']}")
    stamped = now()
    decisions = {}
    for d in snap.values["drafts"]:
        auto = gate.decide(d)
        if ask is not None and auto["action"] == "approve" and ask(d) != "y":
            auto = {**auto, "action": "reject", "decided_by": "person", "reason": "not approved on review"}
        elif ask is not None and auto["action"] == "approve":
            auto = {**auto, "decided_by": "person+gate"}
        decisions[d["place_id"]] = auto
    doc = {"run_id": run_id, "decisions": decisions, "replies_ingested_at": stamped.isoformat(),
           "decided_at": stamped.isoformat()}
    reason = validate_resume_payload({"decisions": decisions, "replies_ingested_at": doc["replies_ingested_at"]})
    if reason:
        print(f"[runner] review: invalid decisions: {reason}")
        return 1
    try:
        store.write_json(decisions_object(run_id), doc, 0)   # 0: must not exist yet
    except StaleObject:
        print(f"[runner] review: {run_id} already has decisions; left as they are.")
        return 0
    approved = sum(d["action"] == "approve" for d in decisions.values())
    print(f"[runner] review: {run_id} approved {approved}, rejected {len(decisions) - approved}.")
    return 0


def resume_run(run_id: str, *, deps: Deps, store, push_leads: Callable[[], None], owner: str) -> int:
    lock_generation = store.acquire_lock(lock_object(run_id), owner)
    try:
        doc, _ = store.read_json(decisions_object(run_id))
        if not doc:
            print(f"[runner] no decisions for {run_id}. Review first: gated-outreach review {run_id}")
            return 1
        path = local_checkpoint(run_id)
        clear_local(path)
        generation = store.pull(checkpoint_object(run_id), path)
        if generation == 0:
            print(f"[runner] no checkpoint for {run_id} in the store.")
            return 1
        app, conn = open_app(deps, path)
        with closing(conn):
            cfg = thread(run_id)
            snap = app.get_state(cfg)
            persist = _Persister(store, run_id, conn, generation, push_leads)
            if waiting_for_review(snap):
                payload = {"decisions": doc.get("decisions"), "replies_ingested_at": doc.get("replies_ingested_at")}
                reason = validate_resume_payload(payload)
                if reason:
                    print(f"[runner] decisions for {run_id} are invalid: {reason}. Nothing was sent. Re-run the review.")
                    return 1
                _drive(app, Command(resume=payload), cfg, persist)
            elif snap.next:
                print(f"[runner] {run_id} stopped before {snap.next[0]}; continuing it.")
                _drive(app, None, cfg, persist)
            elif snap.values.get("aborted") or summarize(snap.values)["failed"]:
                print(f"[runner] {run_id} has failed sends; retrying them with the same idempotency keys.")
                _reopen_failed(app, cfg)
                _drive(app, None, cfg, persist)
            else:
                print(f"[runner] {run_id} already finished.")
            if waiting_for_review(app.get_state(cfg)):
                print(f"[runner] {run_id} is still waiting for review after resume; nothing more was sent.")
                return 1
            summary = summarize(app.get_state(cfg).values)
            _print_summary(summary)
            return exit_code(summary)
    finally:
        store.release_lock(lock_object(run_id), lock_generation)
