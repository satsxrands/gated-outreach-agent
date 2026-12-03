"""The gate: any doubt is a reject.

Run in code, over a drafted email, to decide approve or reject. It approves only when the
guard ran AND found nothing. A draft the guard never saw ("unchecked") and a draft with any
breach ("flagged") are both rejected: the cost of a missed send is one lost lead, the cost
of a bad send is a stranger's inbox.
"""
from .send_checks import content_hash


def decide(draft: dict) -> dict:
    """The gate's decision for one draft, in the shape the review payload uses."""
    sha = content_hash(draft["subject"], draft["body"])
    if "guard" not in draft or draft["guard"] is None:
        reason = "unchecked: the guard never ran on this draft"
    elif draft["guard"]:
        reason = "flagged: " + "; ".join(draft["guard"])
    else:
        return {"action": "approve", "reviewed_sha256": sha, "decided_by": "gate"}
    return {"action": "reject", "reviewed_sha256": sha, "decided_by": "gate", "reason": reason}
