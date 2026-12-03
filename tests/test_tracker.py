from datetime import datetime, timezone

import pytest

from gated_outreach import tracker

LEAD = {"place_id": "p1", "name": "Example Pipes", "category": "Plumber", "suburb": "Bristol", "score": 55,
        "gaps": ["no website"], "reviews": 2}


def test_upsert_is_idempotent_and_get_leads_filters():
    assert tracker.upsert_lead(LEAD, "studio") is True
    assert tracker.upsert_lead(LEAD, "studio") is False
    assert tracker.get_leads(campaign="studio", min_score=50)[0]["gaps"] == ["no website"]
    assert tracker.get_leads(campaign="other") == [] and tracker.get_leads(min_score=60) == []


def test_mark_emailed_and_cross_run_dedup_by_address():
    tracker.upsert_lead(LEAD, "studio")
    tracker.mark_emailed("p1", " Info@Bob.example.org ")
    assert tracker.already_contacted("p1")
    assert tracker.email_already_contacted("info@bob.example.org", "studio")
    assert not tracker.email_already_contacted("info@bob.example.org", "other")
    assert not tracker.email_already_contacted("", "studio")


def test_mark_gated_only_downgrades_new_leads():
    tracker.upsert_lead(LEAD, "studio")
    tracker.mark_emailed("p1", "a@b.example.org")
    tracker.mark_gated("p1", "no_email")
    assert tracker.get_leads(status="emailed")
    with pytest.raises(ValueError):
        tracker.mark_gated("p1", "bogus")


def test_suppression_is_case_and_space_insensitive_and_global():
    assert tracker.suppress_email(" Sam@Shop.example.org ", "STOP") is True
    assert tracker.suppress_email("sam@shop.example.org") is False
    assert tracker.is_suppressed("SAM@shop.example.org") and not tracker.is_suppressed("other@shop.example.org")
    assert not tracker.is_suppressed(None) and tracker.suppress_email("") is False


def test_places_cache_round_trips_and_a_corrupt_row_is_a_miss():
    when = datetime(2030, 1, 1, tzinfo=timezone.utc)
    assert tracker.get_places_answer("k") is None
    tracker.save_places_answer("k", [{"id": "a"}], when)
    assert tracker.get_places_answer("k") == (when, [{"id": "a"}])
    with tracker._conn() as conn:
        conn.execute("UPDATE places_search_cache SET places = ? WHERE request_key = 'k'", (b"junk",))
    assert tracker.get_places_answer("k") is None
