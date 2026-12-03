"""Shared helpers for the eval runners.

Secret-like strings are never stored in the case files (so no scanner or reader mistakes
them for real credentials); a case writes a {{PLACEHOLDER}} and the runner builds the
string at run time.
"""
import json
import time
from datetime import datetime, timezone
from pathlib import Path

PLACEHOLDERS = {
    "{{FAKE_ANTHROPIC_KEY}}": "sk-" + "ant-" + "api03-" + "Z" * 30,
    "{{FAKE_RESEND_KEY}}": "re_" + "Q" * 24,
    "{{FAKE_GOOGLE_KEY}}": "AI" + "za" + "Y" * 35,
    "{{FAKE_HEX_TOKEN}}": "9f" * 20,
    "{{EM_DASH}}": "\u2014",
}


def expand(value):
    if isinstance(value, str):
        for key, replacement in PLACEHOLDERS.items():
            value = value.replace(key, replacement)
        return value
    if isinstance(value, list):
        return [expand(v) for v in value]
    if isinstance(value, dict):
        return {k: expand(v) for k, v in value.items()}
    return value


def load_cases(here: Path) -> list:
    cases = expand(json.loads((here / "cases.json").read_text()))
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    return cases


def write_record(here: Path, name: str, mode: str, model: str, results: list, started: float) -> None:
    """Keep each run so before and after a prompt, model or rule change can be compared."""
    (here / "runs").mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    graded = [r for r in results if not r.get("skipped")]
    record = {"set": name, "run_at": stamp, "mode": mode, "model": model,
              "passed": sum(r["pass"] for r in graded), "graded": len(graded),
              "skipped": len(results) - len(graded), "seconds": round(time.time() - started, 1),
              "results": results}
    (here / "runs" / f"{stamp}-{mode}.json").write_text(json.dumps(record, indent=2))


def summary_line(name: str, results: list) -> str:
    graded = [r for r in results if not r.get("skipped")]
    passed = sum(r["pass"] for r in graded)
    skipped = len(results) - len(graded)
    return f"{name}: {passed}/{len(graded)} passed" + (f", {skipped} skipped (need the live model)" if skipped else "")
