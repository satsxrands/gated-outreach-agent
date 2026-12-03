"""A fake outreach world for graph and runner tests: deterministic leads, a fake mailbox that
records idempotency keys, and switches to fail or crash on a lead."""
from datetime import datetime, timezone

from gated_outreach.campaigns.example_studio import EXAMPLE_STUDIO as CAMPAIGN
from gated_outreach.pipeline import make_guard
from gated_outreach.send_graph import Deps
from gated_outreach.sender import SendOutcome

RUN = "studio-2030-01-07"
NOW = datetime(2030, 1, 7, 6, 0, tzinfo=timezone.utc)


class World:
    def __init__(self, n=3, guard=True):
        self.leads = [{"place_id": f"p{i}", "name": f"Biz {i}", "category": "Plumber"} for i in range(n)]
        self.suppressed, self.fail_on, self.crash_on = set(), set(), set()
        self.sent, self.bodies, self.marked = [], {}, []
        self.notified = self.drafted = 0
        self.clock = NOW
        self.with_guard = guard

    def email(self, place_id):
        return f"info@{place_id}.example.org"

    def deps(self):
        return Deps(
            scout=lambda: None,
            select_candidates=lambda limit: [{"lead": l, "email": self.email(l["place_id"])} for l in self.leads[:limit]],
            draft=self._draft, notify=self._notify, send=self._send,
            is_suppressed=lambda e: e in self.suppressed,
            already_contacted=lambda e: any(m == e for _, m in self.marked),
            mark_emailed=lambda pid, email: self.marked.append((pid, email)),
            now=lambda: self.clock,
            guard=make_guard(CAMPAIGN) if self.with_guard else None,
        )

    def _draft(self, lead, email):
        self.drafted += 1
        body = (f"Hi there,\n\nWe build simple websites for local trades. Would a short call be useful?\n\n"
                f"{CAMPAIGN.signoff}\n--\n{CAMPAIGN.optout_line}")
        return {"subject": "A simple website for your business", "body": body}

    def _notify(self, state):
        self.notified += 1

    def _send(self, draft, subject, body, key):
        if draft["place_id"] in self.crash_on:
            raise RuntimeError(f"process died while sending {draft['place_id']}")
        if draft["place_id"] in self.fail_on:
            return SendOutcome(ok=False, error=f"422 rejected {draft['place_id']}")
        self.sent.append(key)
        self.bodies[key] = body
        return SendOutcome(ok=True, resend_id=f"id_{draft['place_id']}")


def approve_all(state, ingested_at):
    return {"decisions": {d["place_id"]: {"action": "approve", "reviewed_sha256": d["body_sha256"]}
                          for d in state["drafts"]},
            "replies_ingested_at": ingested_at.isoformat()}
