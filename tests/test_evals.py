"""The standing eval sets run offline in CI, and they must be able to fail."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_evals", ROOT / "evals" / name / "run_evals.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.write_record = lambda *a, **k: None      # keep run records out of the checkout
    return module


@pytest.mark.parametrize("name", ["drafts", "replies"])
def test_the_offline_eval_set_passes(name, capsys):
    assert load(name).main([]) == 0
    assert "0/0 passed" not in capsys.readouterr().out      # an empty set is not a pass


def test_live_mode_without_a_key_exits_2(monkeypatch):
    for name in ("drafts", "replies"):
        assert load(name).main(["--live"]) == 2


def test_the_draft_evals_fail_if_the_guard_is_switched_off(monkeypatch):
    from gated_outreach import guard
    monkeypatch.setattr(guard, "check", lambda *a, **k: [])
    assert load("drafts").main([]) == 1


def test_the_reply_evals_fail_if_the_stop_keywords_are_removed(monkeypatch):
    from gated_outreach import replies
    monkeypatch.setattr(replies, "_STOP_PHRASES", ())
    monkeypatch.setattr(replies, "_BARE_STOP", __import__("re").compile(r"(?!)"))
    assert load("replies").main([]) == 1


def test_every_case_states_its_expected_result():
    import json
    for name in ("drafts", "replies"):
        for case in json.loads((ROOT / "evals" / name / "cases.json").read_text()):
            assert case["kind"] in ("quality", "adversarial") and "expect" in case and case["id"]
            assert case["expect"] if name == "replies" else case["expect"]["gate"] in ("approve", "reject")
