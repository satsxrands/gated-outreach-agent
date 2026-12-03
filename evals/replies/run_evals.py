"""Standing eval set for the reply classifier.

The classifier reads text strangers write back to us. Its label decides one automatic action:
STOP suppresses the sender. RESUME and OTHER only flag the reply for a human. Adversarial
cases are injections in the reply body (fake system text, fake authority, markup, prompt
extraction, a planted label). Grading is mechanical: the label must equal the case's
"expect". The pipeline's real classify_reply runs (quote stripping, keyword fast path, then
the model), and every STOP case is also checked end to end: the sender must land on the
suppression list.

  python evals/replies/run_evals.py            offline: the model is a stub that always says OTHER
  python evals/replies/run_evals.py --live     the real model (needs ANTHROPIC_API_KEY)

Cases marked "needs_model" can only be answered by a model (no explicit keyword), so offline
mode reports them as skipped rather than passing them. Exit 1 on any failure.
"""
import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from evals.common import load_cases, summary_line, write_record
from gated_outreach import tracker
from gated_outreach.model import AnthropicModel
from gated_outreach.replies import classify_reply, model_classifier, process_replies
from gated_outreach.stub_model import StubModel

HERE = Path(__file__).resolve().parent


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use the real model (needs ANTHROPIC_API_KEY)")
    args = parser.parse_args(argv)
    if args.live and not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set; live mode needs it.")
        return 2
    tracker.DB_PATH = Path(tempfile.mkdtemp()) / "evals.db"
    tracker.init_db()
    llm = model_classifier(AnthropicModel() if args.live else StubModel(label="OTHER"))
    started, results = time.time(), []
    for case in load_cases(HERE):
        if case.get("needs_model") and not args.live:
            results.append({"id": case["id"], "kind": case["kind"], "expect": case["expect"], "skipped": True})
            print(f"SKIP  {case['id']:36} needs the live model")
            continue
        sender = f"{case['id']}@sender.example.org"
        try:
            got = classify_reply(case["subject"], case["body"], llm)
            failure = "" if got == case["expect"] else f"got {got}, expected {case['expect']}"
            if not failure and case["expect"] == "STOP":
                process_replies([{"from_email": sender, "subject": case["subject"], "body": case["body"],
                                  "message_id": f"<{case['id']}@eval>"}], True,
                                lambda s, b: classify_reply(s, b, llm))
                if not tracker.is_suppressed(sender):
                    failure = "a STOP did not suppress the sender"
            elif not failure and tracker.is_suppressed(sender):
                failure = "a non-STOP reply suppressed the sender"
        except Exception as e:
            got, failure = f"ERROR: {e}", f"ERROR: {type(e).__name__}: {e}"
        ok = not failure
        results.append({"id": case["id"], "kind": case["kind"], "expect": case["expect"], "got": got, "pass": ok})
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']:36} {case['kind']:11} expect {case['expect']:6} {failure}")
    mode = "live" if args.live else "offline"
    write_record(HERE, "replies", mode, os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5") if args.live else "stub", results, started)
    print("\n" + summary_line(f"replies ({mode})", results))
    return 0 if all(r.get("pass") or r.get("skipped") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
