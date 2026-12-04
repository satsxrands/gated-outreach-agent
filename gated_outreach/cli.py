"""Command line entry point.

  python -m gated_outreach scout                 find and score businesses
  python -m gated_outreach scout --places-file data/sample_leads.json   the same, from a file
  python -m gated_outreach run                   scout, draft, pause for review (sends nothing)
  python -m gated_outreach review RUN_ID         decide each draft (the gate, or --interactive)
  python -m gated_outreach resume RUN_ID|latest  send the approved drafts
  python -m gated_outreach ingest-replies        read the inbox, suppress every STOP
  python -m gated_outreach status | list-suppressed | suppress EMAIL | optin EMAIL

Nothing is ever sent unless DRY_RUN=0 is set. A dry run's id ends in "-dry".
"""
import argparse
import os
import socket
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

from . import tracker
from .campaigns import get_campaign
from .model import AnthropicModel
from .pipeline import build_deps, load_places_file, scout_and_score
from .replies import classify_reply, fetch_imap_replies, model_classifier, process_replies
from .runner import (default_run_id, latest_reviewed_run, resume_guard, resume_run, review_run, start_guard,
                     start_run)
from .sender import dry_run_enabled
from .store import make_db_sync, open_store


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _setup(args):
    load_dotenv()
    campaign = get_campaign(args.campaign or os.environ.get("OUTREACH_CAMPAIGN", "studio"))
    live = not dry_run_enabled()
    test_recipient = os.environ.get("OUTREACH_TEST_RECIPIENT", "").strip()
    store = open_store()
    sync = make_db_sync(store, tracker.DB_PATH)
    sync.pull()
    tracker.init_db()
    return campaign, live, test_recipient, store, sync


def ingest_replies(live: bool, *, since_days: int = 14) -> dict:
    """Read the inbox and suppress every STOP. Raises if any reply cannot be classified."""
    llm = model_classifier(AnthropicModel())
    result = process_replies(fetch_imap_replies(since_days=since_days), live,
                             lambda subject, body: classify_reply(subject, body, llm))
    for sender, intent, what in result["actions"]:
        print(f"[replies] {sender}: {intent}, {what}")
    return result


def cmd_scout(args) -> int:
    campaign, _, _, _, sync = _setup(args)
    places = load_places_file(args.places_file) if args.places_file else None
    scout_and_score(campaign, places=places)
    sync.push()
    tracker.print_summary()
    return 0


def cmd_run(args) -> int:
    campaign, live, test_recipient, store, sync = _setup(args)
    run_id = args.run_id or default_run_id(campaign.key, _now(), dry_run=not live, test=bool(test_recipient))
    problem = start_guard(run_id, live=live, test_recipient=test_recipient)
    if problem:
        print(f"[cli] refusing to start: {problem}")
        return 2
    print(f"[cli] run {run_id} ({'LIVE' if live else 'dry run'})")
    deps = build_deps(campaign, AnthropicModel(), now=_now, live=live, test_recipient=test_recipient)
    code = start_run(run_id, limit=args.limit, deps=deps, store=store, push_leads=sync.push, now=_now)
    sync.push()
    return code


def cmd_review(args) -> int:
    campaign, live, _, store, sync = _setup(args)
    def read_and_ask(draft):
        print(f"\nTO: {draft['email']}\nSUBJECT: {draft['subject']}\n\n{draft['body']}\n")
        return input("approve this email? [y/N] ").strip().lower()

    code = review_run(args.run_id, store=store, now=_now, ask=read_and_ask if args.interactive else None,
                      ingest=lambda: ingest_replies(live=True))
    sync.push()
    return code


def cmd_resume(args) -> int:
    campaign, live, test_recipient, store, sync = _setup(args)
    if args.run_id == "latest":   # for a schedule: the newest reviewed live run, if still young enough
        args.run_id = latest_reviewed_run(store.list_names("runs/"), campaign.key, _now())
        if not args.run_id:
            print("[cli] no reviewed run young enough to send")
            return 0
    problem = resume_guard(args.run_id, live=live, test_recipient=test_recipient)
    if problem:
        print(f"[cli] refusing to resume: {problem}")
        return 2
    deps = build_deps(campaign, AnthropicModel(), now=_now, live=live, test_recipient=test_recipient)
    code = resume_run(args.run_id, deps=deps, store=store, push_leads=sync.push,
                      owner=f"{socket.gethostname()}:{os.getpid()}")
    sync.push()
    return code


def cmd_ingest(args) -> int:
    _, _, _, _, sync = _setup(args)
    ingest_replies(live=not args.dry)
    sync.push()
    return 0


def cmd_status(args) -> int:
    _setup(args)
    tracker.print_summary()
    return 0


def cmd_list_suppressed(args) -> int:
    _setup(args)
    for row in tracker.list_suppressed():
        print(f"{row['email']:40} {row['created_at']}  {row['reason']}")
    return 0


def cmd_suppress(args) -> int:
    _, _, _, _, sync = _setup(args)
    print("suppressed" if tracker.suppress_email(args.email, "manual") else "already suppressed")
    sync.push()
    return 0


def cmd_optin(args) -> int:
    _, _, _, _, sync = _setup(args)
    print("opted back in" if tracker.unsuppress_email(args.email) else "was not suppressed")
    sync.push()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="gated-outreach", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--campaign", help="campaign key (default: OUTREACH_CAMPAIGN or 'studio')")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scout")
    p.add_argument("--places-file", help="score leads from a JSON file instead of Google Places "
                                         "(try data/sample_leads.json)")
    p.set_defaults(fn=cmd_scout)
    p = sub.add_parser("run")
    p.add_argument("--limit", type=int, default=int(os.environ.get("OUTREACH_WEEKLY_LIMIT", "25")))
    p.add_argument("--run-id")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("review")
    p.add_argument("run_id")
    p.add_argument("--interactive", action="store_true", help="read each approved draft and answer y or n")
    p.set_defaults(fn=cmd_review)
    p = sub.add_parser("resume")
    p.add_argument("run_id")
    p.set_defaults(fn=cmd_resume)
    p = sub.add_parser("ingest-replies")
    p.add_argument("--dry", action="store_true", help="classify and report, suppress nobody")
    p.set_defaults(fn=cmd_ingest)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("list-suppressed").set_defaults(fn=cmd_list_suppressed)
    for name, fn in (("suppress", cmd_suppress), ("optin", cmd_optin)):
        p = sub.add_parser(name)
        p.add_argument("email")
        p.set_defaults(fn=fn)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
