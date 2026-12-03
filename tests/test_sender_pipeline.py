import pytest

from support import CAMPAIGN, NOW
from gated_outreach import pipeline, tracker
from gated_outreach.sender import SendOutcome, dry_run_enabled, send_once
from gated_outreach.stub_model import StubModel


class FakeResend:
    def __init__(self, result=None, error=None):
        self.calls, self.result, self.error = [], result if result is not None else {"id": "re-fake-id"}, error

    def send(self, params, options):
        self.calls.append((params, options))
        if self.error:
            raise self.error
        return self.result


def live(**kw):
    return send_once(to="sam@shop.example.org", subject="Hello", body="Hi\n\nBody", campaign=CAMPAIGN,
                     idempotency_key="run:p1", dry_run=False, api_key="test-key", **kw)


def test_dry_run_is_the_default_everywhere(capsys):
    assert dry_run_enabled() is True
    out = send_once(to="sam@shop.example.org", subject="S", body="B", campaign=CAMPAIGN, idempotency_key="k")
    assert out == SendOutcome(ok=True, resend_id="dry-run") and "[DRY RUN]" in capsys.readouterr().out


@pytest.mark.parametrize("value,expected", [("0", False), ("false", False), ("NO", False), ("1", True), ("", True), ("yes", True)])
def test_only_an_explicit_zero_turns_dry_run_off(monkeypatch, value, expected):
    monkeypatch.setenv("DRY_RUN", value)
    assert dry_run_enabled() is expected


def test_a_live_send_carries_an_idempotency_key_and_the_reply_to():
    client = FakeResend()
    assert live(client=client) == SendOutcome(ok=True, resend_id="re-fake-id")
    params, options = client.calls[0]
    assert options == {"idempotency_key": "run:p1"} and params["to"] == ["sam@shop.example.org"]
    assert params["reply_to"] == CAMPAIGN.reply_to and params["from"].endswith("<hello@studio.example.com>")


def test_the_test_recipient_redirects_every_send_and_names_the_real_one():
    client = FakeResend()
    live(client=client, test_recipient="me@example.org")
    params, _ = client.calls[0]
    assert params["to"] == ["me@example.org"] and "sam@shop.example.org" in params["subject"]


def test_dashes_are_removed_at_send_time():
    client = FakeResend()
    send_once(to="a@b.example.org", subject="Hi \u2014 there", body="One \u2013 two", campaign=CAMPAIGN,
              idempotency_key="k", dry_run=False, api_key="test-key", client=client)
    params, _ = client.calls[0]
    assert "\u2014" not in params["subject"] and "\u2013" not in params["text"]


def test_failures_are_outcomes_not_exceptions():
    assert not live(client=FakeResend(error=TimeoutError("slow"))).ok
    assert "no id" in live(client=FakeResend(result={})).error
    assert "RESEND_API_KEY" in send_once(to="a@b.example.org", subject="S", body="B", campaign=CAMPAIGN,
                                         idempotency_key="k", dry_run=False).error


def test_a_send_without_an_idempotency_key_is_refused():
    with pytest.raises(ValueError):
        send_once(to="a@b.example.org", subject="S", body="B", campaign=CAMPAIGN, idempotency_key="")


# ---- pipeline ------------------------------------------------------------------

def add(pid, email_site, score=60, category="Plumber"):
    tracker.upsert_lead({"place_id": pid, "name": pid, "category": category, "score": score, "website": email_site}, CAMPAIGN.key)


def test_select_candidates_gates_and_marks_leads_out_of_the_queue():
    for pid, site in [("a", "https://a.example.org"), ("b", "https://b.example.org"), ("c", "https://c.example.org"),
                      ("d", "https://d.example.org"), ("e", "https://e.example.org")]:
        add(pid, site)
    emails = {"https://a.example.org": "info@a.example.org", "https://b.example.org": "",
              "https://c.example.org": "someone@outlook.com", "https://d.example.org": "info@a.example.org",
              "https://e.example.org": "stop@e.example.org"}
    tracker.suppress_email("stop@e.example.org")
    chosen = pipeline.select_candidates(CAMPAIGN, 10, find_email=lambda site: emails[site])
    assert [c["lead"]["place_id"] for c in chosen] == ["a"]
    status = {l["place_id"]: l["status"] for l in tracker.get_leads()}
    assert status == {"a": "new", "b": "no_email", "c": "freemail_only", "d": "duplicate_email", "e": "suppressed"}


def test_select_candidates_respects_the_limit_and_skips_emailed_addresses():
    for i in range(4):
        add(f"p{i}", f"https://p{i}.example.org", score=80 - i)
    tracker.mark_emailed("p0", "info@p0.example.org")
    chosen = pipeline.select_candidates(CAMPAIGN, 2, find_email=lambda site: "info@" + site.split("//")[1])
    assert [c["lead"]["place_id"] for c in chosen] == ["p1", "p2"]


def test_a_draft_that_breaks_a_rule_is_written_again_once_then_left_for_the_gate():
    class Flaky(StubModel):
        def complete(self, system, prompt, max_tokens=700):
            if not self.prompts:
                self.prompts.append(prompt)
                return "SUBJECT: Hello\n---\nCall 0117 496 0000 now."
            return super().complete(system, prompt, max_tokens)
    model = Flaky()
    draft = pipeline.draft_email({"place_id": "p", "name": "Bob", "category": "Locksmith", "suburb": "Bristol"}, CAMPAIGN, model, NOW)
    assert len(model.prompts) == 2 and pipeline.make_guard(CAMPAIGN)(draft, draft["subject"], draft["body"]) == []

    stubborn = StubModel(reply="SUBJECT: Hello\n---\nCall 0117 496 0000 now.")
    draft = pipeline.draft_email({"place_id": "p", "name": "Bob", "category": "Locksmith"}, CAMPAIGN, stubborn, NOW)
    assert len(stubborn.prompts) == 2 and pipeline.make_guard(CAMPAIGN)(draft, draft["subject"], draft["body"])


def test_the_draft_carries_what_the_send_time_guard_needs():
    d = pipeline.draft_email({"place_id": "p", "name": "Bob", "category": "Painter"}, CAMPAIGN, StubModel(), NOW)
    assert d["item_ids"] and d["enrichment_block"] in d["body"] and d["enrichment_values"] and d["item_closes"]


def test_a_dry_run_marks_nobody_as_emailed():
    deps = pipeline.build_deps(CAMPAIGN, StubModel(), now=lambda: NOW, live=False)
    add("p0", "https://p0.example.org")
    deps.mark_emailed("p0", "info@p0.example.org")
    assert not tracker.already_contacted("p0")
    live_deps = pipeline.build_deps(CAMPAIGN, StubModel(), now=lambda: NOW, live=True)
    live_deps.mark_emailed("p0", "info@p0.example.org")
    assert tracker.already_contacted("p0")


def test_a_test_recipient_run_marks_nobody_even_when_live():
    deps = pipeline.build_deps(CAMPAIGN, StubModel(), now=lambda: NOW, live=True, test_recipient="me@example.org")
    add("p0", "https://p0.example.org")
    deps.mark_emailed("p0", "info@p0.example.org")
    assert not tracker.already_contacted("p0")


def test_the_whole_pipeline_dry_run_with_fakes(tmp_path):
    """scout -> draft -> review -> dry-run send, everything faked, nothing leaves the process."""
    from gated_outreach import runner
    from gated_outreach.store import LocalStore
    for i in range(3):
        add(f"p{i}", f"https://p{i}.example.org", category=["Plumber", "Painter", "Electrician"][i])
    store, clock = LocalStore(tmp_path / "s"), (lambda: NOW)
    deps = pipeline.build_deps(CAMPAIGN, StubModel(), now=clock, live=False, scout=lambda: None,
                               find_email=lambda site: "info@" + site.split("//")[1])
    run_id = "studio-2030-01-07-dry"
    assert runner.start_run(run_id, limit=5, deps=deps, store=store, push_leads=lambda: None, now=clock) == 0
    assert runner.review_run(run_id, store=store, now=clock, ingest=lambda: {"counts": {}}) == 0
    assert runner.resume_run(run_id, deps=deps, store=store, push_leads=lambda: None, owner="t") == 0
    assert tracker.get_leads(status="emailed") == []      # a dry run marks nobody
    decisions, _ = store.read_json(runner.decisions_object(run_id))
    assert {d["action"] for d in decisions["decisions"].values()} == {"approve"}
