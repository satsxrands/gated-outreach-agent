"""The shipped sample leads: synthetic, loadable, and scored into the tracker without Google."""
import json
from pathlib import Path

import pytest

from gated_outreach import pipeline, tracker
from gated_outreach.analyzer import score_place
from gated_outreach.campaigns import get_campaign
from gated_outreach.pipeline import load_places_file, scout_and_score

SAMPLE = Path(__file__).resolve().parent.parent / "data" / "sample_leads.json"


def test_sample_leads_are_synthetic():
    """No real business: every website is on a reserved .invalid or example domain, every
    name carries 'Example', and no record holds an email address."""
    places = json.loads(SAMPLE.read_text())
    assert len(places) >= 8
    for p in places:
        assert "Example" in p["displayName"]["text"]
        site = p.get("websiteUri") or ""
        assert site == "" or site.split("/")[2].endswith((".invalid", "example.com"))
        assert "@" not in json.dumps(p)


def test_load_places_file_reads_the_sample():
    places = load_places_file(SAMPLE)
    assert all(p["id"] and p["displayName"]["text"] for p in places)


@pytest.mark.parametrize("content", ['{"id": "x"}', '[{"displayName": {"text": "No id"}}]',
                                     '[{"id": "x", "displayName": "not a dict"}]', "[1, 2]"])
def test_load_places_file_refuses_a_malformed_file(tmp_path, content):
    f = tmp_path / "bad.json"
    f.write_text(content)
    with pytest.raises(ValueError):
        load_places_file(f)


def test_scout_from_the_sample_stores_leads_without_calling_google(monkeypatch):
    monkeypatch.setattr(pipeline, "run_scout", lambda *a, **k: pytest.fail("Google was called"))
    monkeypatch.setattr(pipeline, "analyze_places",
                        lambda places, min_score: [
                            lead for lead in (score_place(p) for p in places)
                            if lead and lead["score"] >= min_score])
    campaign = get_campaign("studio")
    new = scout_and_score(campaign, places=load_places_file(SAMPLE))
    stored = tracker.get_leads(campaign="studio")
    assert new == len(stored) > 0
    assert all("Example" in lead["name"] for lead in stored)
