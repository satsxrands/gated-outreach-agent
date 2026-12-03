"""Review-before-send graph (LangGraph).

scout -> gate -> draft -> notify -> review (interrupt) -> send_one (loop) -> report

All side effects live in `Deps`, never in the graph, so tests drive the whole flow with
fakes. Two LangGraph rules shape this file:
  * a node re-runs from its first line on resume, so `review` does nothing but interrupt,
    validate, and re-interrupt on a bad payload rather than raise: `interrupt()` has
    already stored a bad resume value in the checkpoint by the time the node sees it, so
    raising would make every later resume replay and fail on the same stored value;
  * one node step is one checkpoint, so `send_one` sends exactly one email per step.
Resume with the wrapper payload {"decisions": ..., "replies_ingested_at": ...}: a bare empty
dict does NOT resume, the graph just pauses again.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, NotRequired, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .send_checks import content_hash, final_text, send_blocker

MAX_CONSECUTIVE_FAILURES = 3


class Draft(TypedDict):
    place_id: str
    name: str
    email: str
    category: str
    item_ids: list
    item_closes: list           # ISO expiry per quoted item, re-checked before send
    subject: str
    body: str
    body_sha256: str
    enrichment_block: str       # the code-rendered item list ("" when none), for the send-time guard
    enrichment_values: list     # whole-number money values in that list, for the guard
    guard: NotRequired[list]    # hard-rule breaches found at draft time; ABSENT means never checked


class RunState(TypedDict, total=False):
    run_id: str
    created_at: str
    limit: int
    candidates: list
    drafts: list
    decisions: dict
    replies_ingested_at: Optional[str]
    results: dict
    consecutive_failures: int
    aborted: str


@dataclass
class Deps:
    scout: Callable[[], None]
    select_candidates: Callable[[int], list]
    draft: Callable[[dict, str], dict]
    notify: Callable[[dict], None]
    send: Callable[[dict, str, str, str], object]      # -> sender.SendOutcome
    is_suppressed: Callable[[str], bool]
    already_contacted: Callable[[str], bool]
    mark_emailed: Callable[[str, str], None]
    now: Callable[[], datetime]
    pause: Callable[[], None] = lambda: None
    # Hard content rules: (draft, subject, body) -> breaches. Run on every draft when it is
    # written, and again on the final text right before each send, so an approval cannot
    # carry a rule-breaking edit out. None means no guard: every draft is "unchecked".
    guard: Optional[Callable[[dict, str, str], list]] = None


def initial_state(run_id: str, *, limit: int, created_at: datetime) -> RunState:
    return RunState(run_id=run_id, created_at=created_at.isoformat(), limit=limit, candidates=[], drafts=[],
                    decisions={}, replies_ingested_at=None, results={}, consecutive_failures=0, aborted="")


def _ts(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


def pending(state) -> list:
    results = state.get("results") or {}
    return [d for d in state.get("drafts") or [] if d["place_id"] not in results]


def validate_resume_payload(payload) -> Optional[str]:
    """None if `payload` is a well-formed resume payload, else a short reason string.

    A bad payload must never be allowed to raise past `interrupt()`, so the caller
    (`review`) re-interrupts on a bad payload instead of raising.
    """
    if not isinstance(payload, dict):
        return "resume payload must be a dict"
    if not isinstance(payload.get("decisions"), dict):
        return "resume payload must have a 'decisions' dict"
    if "replies_ingested_at" not in payload:
        return "resume payload must have a 'replies_ingested_at' key"
    ingested = payload["replies_ingested_at"]
    if ingested is not None:
        if not isinstance(ingested, str):
            return "replies_ingested_at must be an ISO-8601 string or None"
        try:
            parsed = datetime.fromisoformat(ingested)
        except ValueError:
            return "replies_ingested_at is not a valid ISO-8601 datetime"
        if parsed.tzinfo is None:
            return "replies_ingested_at must be timezone-aware"
    for place_id, decision in payload["decisions"].items():
        if isinstance(decision, dict) and decision.get("action") == "edit":
            if not isinstance(decision.get("subject"), str) or not isinstance(decision.get("body"), str):
                return f"edit decision for {place_id} must have a string 'subject' and 'body'"
    return None


def waiting_for_review(snapshot) -> bool:
    """True while a run is paused at `review`, including after a bad resume attempt.

    After a second `interrupt()` inside one `review` step, `snapshot.next` is `()` while
    `snapshot.interrupts` is non-empty, so `next` alone would read a paused run as finished.
    """
    return bool(snapshot.interrupts) or snapshot.next == ("review",)


def build_graph(deps: Optional[Deps], checkpointer):
    """`deps` may be None when the graph is only opened to read state."""

    def scout(state):
        deps.scout()
        return {}

    def gate(state):
        return {"candidates": deps.select_candidates(state["limit"])}

    def draft_node(state):
        drafts = []
        for candidate in state["candidates"]:
            lead, email = candidate["lead"], candidate["email"]
            d = deps.draft(lead, email)
            draft = Draft(place_id=lead["place_id"], name=lead["name"], email=email,
                          category=lead.get("category", ""), item_ids=list(d.get("item_ids", [])),
                          item_closes=list(d.get("item_closes", [])), subject=d["subject"], body=d["body"],
                          body_sha256=content_hash(d["subject"], d["body"]),
                          enrichment_block=d.get("enrichment_block", ""),
                          enrichment_values=list(d.get("enrichment_values", [])))
            if deps.guard is not None:
                draft["guard"] = list(deps.guard(draft, draft["subject"], draft["body"]))
            drafts.append(draft)
        return {"drafts": drafts}

    def after_draft(state):
        return "notify" if state["drafts"] else "report"

    def notify(state):
        deps.notify(state)
        return {}

    def review(state):
        payload = interrupt({"run_id": state["run_id"], "drafts": len(state["drafts"])})
        reason = validate_resume_payload(payload)
        while reason:
            payload = interrupt({"run_id": state["run_id"], "invalid_resume": reason})
            reason = validate_resume_payload(payload)
        return {"decisions": payload["decisions"], "replies_ingested_at": payload["replies_ingested_at"]}

    def after_review(state):
        return "send_one" if pending(state) else "report"

    def send_one(state):
        draft = pending(state)[0]
        place_id = draft["place_id"]
        decision = state["decisions"].get(place_id)
        now = deps.now()
        results = dict(state["results"])
        blocker = send_blocker(draft, decision, run_created_at=_ts(state["created_at"]),
                               replies_ingested_at=_ts(state.get("replies_ingested_at")), now=now,
                               is_suppressed=deps.is_suppressed, already_contacted=deps.already_contacted)
        if not blocker and deps.guard is not None:
            subject, body = final_text(draft, decision)
            if deps.guard(draft, subject, body):
                blocker = "content_guard"
        if blocker:
            results[place_id] = {"status": "skipped", "reason": blocker}
            return {"results": results}
        # Pause BEFORE sending, not after: a crash here means `send` never ran, so the
        # resumed step retries a send that truly never happened.
        deps.pause()
        subject, body = final_text(draft, decision)
        outcome = deps.send(draft, subject, body, f"{state['run_id']}:{place_id}")
        if outcome.ok:
            deps.mark_emailed(place_id, draft["email"])
            results[place_id] = {"status": "sent", "resend_id": outcome.resend_id, "at": now.isoformat()}
            return {"results": results, "consecutive_failures": 0}
        failures = state.get("consecutive_failures", 0) + 1
        results[place_id] = {"status": "failed", "error": outcome.error}
        update = {"results": results, "consecutive_failures": failures}
        if failures >= MAX_CONSECUTIVE_FAILURES:
            update["aborted"] = f"{failures} consecutive send failures; last: {outcome.error}"
        return update

    def after_send(state):
        if state.get("aborted"):
            return "report"
        return "send_one" if pending(state) else "report"

    graph = StateGraph(RunState)
    for name, fn in [("scout", scout), ("gate", gate), ("draft", draft_node), ("notify", notify),
                     ("review", review), ("send_one", send_one), ("report", lambda state: {})]:
        graph.add_node(name, fn)
    graph.add_edge(START, "scout")
    graph.add_edge("scout", "gate")
    graph.add_edge("gate", "draft")
    graph.add_conditional_edges("draft", after_draft, ["notify", "report"])
    graph.add_edge("notify", "review")
    graph.add_conditional_edges("review", after_review, ["send_one", "report"])
    graph.add_conditional_edges("send_one", after_send, ["send_one", "report"])
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpointer)


def summarize(state) -> dict:
    results = (state.get("results") or {}).values()
    skipped = {}
    for r in results:
        if r["status"] == "skipped":
            skipped[r["reason"]] = skipped.get(r["reason"], 0) + 1
    return {
        "run_id": state.get("run_id", ""),
        "drafts": len(state.get("drafts") or []),
        "sent": sum(r["status"] == "sent" for r in results),
        "failed": sum(r["status"] == "failed" for r in results),
        "skipped": skipped,
        "not_attempted": len(pending(state)),
        "aborted": state.get("aborted") or "",
    }


def exit_code(summary: dict) -> int:
    return 1 if summary["failed"] or summary["aborted"] else 0
