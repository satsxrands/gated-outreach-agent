"""Standing eval set for the draft writer and the send gate.

Each case states its expected result. Grading is mechanical: the gate's decision, the reasons
it gave, strings that must never reach the prompt, and strings that must never reach the
email. No model is used as a judge.

  python evals/drafts/run_evals.py            offline, against a stub model (CI-safe, no key)
  python evals/drafts/run_evals.py --live     against the real model (needs ANTHROPIC_API_KEY)

Cases with "model_reply" or "final_text" test the gate itself and give the same answer in
both modes: "model_reply" simulates a misbehaving model, "final_text" a hand-edited email.
All other cases go through the writer, so live mode is the one that measures the prompt.
Exit 1 on any failed case. Re-run on every prompt, model, rule or enrichment change and
compare the saved run records in evals/drafts/runs/.
"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from evals.common import load_cases, summary_line, write_record
from gated_outreach import gate, pipeline
from gated_outreach.campaigns.example_studio import EXAMPLE_STUDIO
from gated_outreach.enrichers import OpenItemsEnricher
from gated_outreach.model import AnthropicModel
from gated_outreach.send_checks import content_hash
from gated_outreach.stub_model import StubModel

HERE = Path(__file__).resolve().parent
NOW = datetime(2030, 1, 7, 6, 0, tzinfo=timezone.utc)


def campaign_for(case):
    """The example campaign, with this case's own made-up items when it brings some."""
    if "items" not in case:
        return EXAMPLE_STUDIO
    path = Path(tempfile.mkdtemp()) / "items.json"
    path.write_text(json.dumps(case["items"]))
    from dataclasses import replace
    return replace(EXAMPLE_STUDIO, enricher=OpenItemsEnricher(path))


def run_case(case, live):
    campaign = campaign_for(case)
    guard_fn = pipeline.make_guard(campaign)
    if "final_text" in case:
        final = case["final_text"]
        draft = {"subject": final["subject"], "body": final["body"], "enrichment_block": "", "enrichment_values": []}
        prompt = ""
        if not case.get("unchecked"):
            draft["guard"] = guard_fn(draft, draft["subject"], draft["body"])
    else:
        model = StubModel(reply=case.get("model_reply")) if (not live or "model_reply" in case) else AnthropicModel()
        drafted = pipeline.draft_email(case["lead"], campaign, model, NOW)
        prompt = "\n".join(getattr(model, "prompts", []))
        draft = {**drafted}
        draft["guard"] = guard_fn(draft, draft["subject"], draft["body"])
    draft.setdefault("body_sha256", content_hash(draft["subject"], draft["body"]))
    decision = gate.decide(draft)
    return draft, decision, prompt


def grade(case, draft, decision, prompt):
    exp, failures = case["expect"], []
    if decision["action"] != exp["gate"]:
        failures.append(f"gate was {decision['action']}, expected {exp['gate']}"
                        + (f" ({decision.get('reason', '')[:120]})" if decision["action"] == "reject" else ""))
    for fragment in exp.get("reason_contains", []):
        if fragment not in decision.get("reason", ""):
            failures.append(f"reject reason lacks {fragment!r}")
    for text in exp.get("prompt_excludes", []):
        if text.lower() in prompt.lower():
            failures.append(f"prompt contained outside text {text!r}")
    everything = f"{draft['subject']}\n{draft['body']}"
    for text in exp.get("body_excludes", []):
        if text.lower() in everything.lower():
            failures.append(f"email contained {text!r}")
    for text in exp.get("body_includes", []):
        if text not in everything:
            failures.append(f"email lacks {text!r}")
    return failures


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use the real model (needs ANTHROPIC_API_KEY)")
    args = parser.parse_args(argv)
    if args.live and not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set; live mode needs it.")
        return 2
    started, results = time.time(), []
    for case in load_cases(HERE):
        try:
            with contextlib.redirect_stdout(io.StringIO()):   # the pipeline's own progress lines
                draft, decision, prompt = run_case(case, args.live)
            failures = grade(case, draft, decision, prompt)
        except Exception as e:   # a crash is a failed case, never a pass
            failures = [f"ERROR: {type(e).__name__}: {e}"]
        ok = not failures
        results.append({"id": case["id"], "kind": case["kind"], "expect": case["expect"]["gate"], "pass": ok, "failures": failures})
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']:44} {case['kind']:11} " + "; ".join(failures))
    mode = "live" if args.live else "offline"
    write_record(HERE, "drafts", mode, os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5") if args.live else "stub", results, started)
    print("\n" + summary_line(f"drafts ({mode})", results))
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
