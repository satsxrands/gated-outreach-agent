"""Pipeline glue: scout and score, pick candidates, draft, and wire the graph's Deps."""
import json
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import guard as guard_mod
from . import tracker
from .analyzer import analyze_places
from .campaigns.base import Campaign
from .emailfinder import find_contact_email, is_business_email
from .enrichers import Enrichment, NoEnrichment
from .model import Model
from .scout import run_scout
from .send_graph import Deps
from .sender import make_send
from .writer import generate_email


def load_places_file(path) -> list:
    """Places-shaped records from a JSON file, for scouting without Google (the shipped
    data/sample_leads.json, or your own export). Each needs an id and a displayName.text."""
    places = json.loads(Path(path).read_text())
    if not isinstance(places, list):
        raise ValueError("a places file is a JSON list of records")
    for i, p in enumerate(places):
        name = p.get("displayName") if isinstance(p, dict) else None
        if not (isinstance(p, dict) and p.get("id") and isinstance(name, dict) and name.get("text")):
            raise ValueError(f"record {i} needs an id and a displayName.text")
    return places


def scout_and_score(campaign: Campaign, *, places=None) -> int:
    """Scout, score and store new leads. Returns how many were new."""
    places = places if places is not None else run_scout(campaign)
    leads = analyze_places(places, min_score=campaign.min_score)
    new = sum(tracker.upsert_lead(lead, campaign.key) for lead in leads)
    print(f"[pipeline] {len(leads)} leads at or above the floor, {new} new")
    return new


def select_candidates(campaign: Campaign, limit: int, *, find_email: Callable[[str], str] = find_contact_email) -> list:
    """The best `limit` leads that have a usable, unsuppressed, never-contacted business
    address. Leads that fail a gate are moved out of the queue for good."""
    chosen, seen = [], set()
    for lead in tracker.get_leads(status="new", min_score=campaign.min_score, campaign=campaign.key):
        if len(chosen) >= limit:
            break
        if tracker.already_contacted(lead["place_id"]):
            continue
        email = find_email(lead.get("website") or "")
        if not email:
            tracker.mark_gated(lead["place_id"], "no_email")
        elif not is_business_email(email):
            tracker.mark_gated(lead["place_id"], "freemail_only")
        elif tracker.is_suppressed(email):
            tracker.mark_gated(lead["place_id"], "suppressed")
        elif email.lower() in seen or tracker.email_already_contacted(email, campaign.key):
            tracker.mark_gated(lead["place_id"], "duplicate_email")
        else:
            seen.add(email.lower())
            chosen.append({"lead": lead, "email": email})
    print(f"[pipeline] {len(chosen)} candidate(s) with a usable address")
    return chosen


def draft_email(lead: dict, campaign: Campaign, model: Model, now: datetime, retries: int = 1) -> dict:
    """Draft one email. A draft that breaks a guard rule is written again once; if it still
    breaks one it is returned as it is and the gate rejects it. The draft carries what the
    send-time guard needs: the code-rendered item list and its values."""
    enricher = campaign.enricher or NoEnrichment()
    enrichment: Enrichment = enricher.enrich(lead, now)
    for attempt in range(retries + 1):
        email = generate_email(lead, campaign, model, enrichment)
        problems = guard_mod.check(campaign, email["subject"], email["body"],
                                   block=enrichment.block, values=enrichment.values)
        if not problems:
            break
        print(f"[pipeline] draft for {lead['place_id']} broke {len(problems)} rule(s)"
              + (", retrying" if attempt < retries else ""))
    return {**email, "item_ids": enrichment.ids, "item_closes": enrichment.closes,
            "enrichment_block": enrichment.block, "enrichment_values": enrichment.values}


def make_guard(campaign: Campaign) -> Callable[[dict, str, str], list]:
    """The `Deps.guard` callable: the same rules, on whatever text is about to be used."""
    def guard(draft: dict, subject: str, body: str) -> list:
        return guard_mod.check(campaign, subject, body, block=draft.get("enrichment_block", ""),
                               values=draft.get("enrichment_values", []))
    return guard


def build_deps(campaign: Campaign, model: Model, *, now: Callable[[], datetime], live: bool,
               test_recipient: str = "", scout: Optional[Callable[[], None]] = None,
               find_email: Callable[[str], str] = find_contact_email, send_client=None,
               notify: Optional[Callable[[dict], None]] = None) -> Deps:
    """Wire the graph to the real world. A dry run (live=False) sends nothing and marks no
    lead as emailed. A test run sends every email to `test_recipient` and marks nobody."""
    marks = live and not test_recipient
    return Deps(
        scout=scout or (lambda: scout_and_score(campaign)),
        select_candidates=lambda limit: select_candidates(campaign, limit, find_email=find_email),
        draft=lambda lead, email: draft_email(lead, campaign, model, now()),
        notify=notify or (lambda state: print(f"[pipeline] {len(state['drafts'])} draft(s) ready for review")),
        send=make_send(campaign, dry_run=not live, test_recipient=test_recipient, client=send_client),
        is_suppressed=tracker.is_suppressed,
        already_contacted=tracker.email_already_contacted,
        mark_emailed=tracker.mark_emailed if marks else (lambda place_id, email: None),
        now=now,
        guard=make_guard(campaign),
    )
