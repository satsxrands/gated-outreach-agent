import pytest

from support import CAMPAIGN
from gated_outreach import analyzer, emailfinder, scout, tracker


# ---- scout -------------------------------------------------------------------

def test_scout_caches_answers_and_replays_them(monkeypatch):
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "fake-key-for-tests")
    calls = []
    monkeypatch.setattr(scout, "_search_nearby", lambda lat, lng, t, radius=2000: calls.append(t) or [{"id": f"id-{t}"}])
    monkeypatch.setattr(scout.time, "sleep", lambda s: None)
    one = [("Bristol", 51.0, -2.0)]
    first = scout.run_scout(CAMPAIGN, locations=one)
    assert len(first) == 3 and len(calls) == 3
    second = scout.run_scout(CAMPAIGN, locations=one)
    assert len(second) == 3 and len(calls) == 3          # served from SQLite, no new searches


def test_scout_refetches_after_the_refresh_window(monkeypatch):
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "fake-key-for-tests")
    monkeypatch.setenv("SCOUT_REFRESH_DAYS", "0")
    calls = []
    monkeypatch.setattr(scout, "_search_nearby", lambda lat, lng, t, radius=2000: calls.append(t) or [])
    monkeypatch.setattr(scout.time, "sleep", lambda s: None)
    scout.run_scout(CAMPAIGN, locations=[("B", 1.0, 1.0)], categories=[("Plumber", "plumber")])
    scout.run_scout(CAMPAIGN, locations=[("B", 1.0, 1.0)], categories=[("Plumber", "plumber")])
    assert len(calls) == 2


def test_scout_dedupes_places_and_tags_them(monkeypatch):
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "fake-key-for-tests")
    monkeypatch.setattr(scout, "_search_nearby", lambda *a, **k: [{"id": "same"}])
    monkeypatch.setattr(scout.time, "sleep", lambda s: None)
    out = scout.run_scout(CAMPAIGN, locations=[("Bristol", 1.0, 1.0)])
    assert len(out) == 1 and out[0]["_category"] == "Plumber" and out[0]["_suburb"] == "Bristol"


def test_scout_without_a_key_fails_loudly_not_with_an_empty_list():
    with pytest.raises(scout.ScoutError, match="all 3 Places searches failed"):
        scout.run_scout(CAMPAIGN, locations=[("Bristol", 1.0, 1.0)])


def test_a_refused_search_is_not_cached(monkeypatch):
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "fake-key-for-tests")
    class Resp:
        status_code = 403; text = "denied"
        def json(self): return {"error": {"status": "PERMISSION_DENIED", "message": "key refused"}}
    monkeypatch.setattr(scout.requests, "post", lambda *a, **k: Resp())
    with pytest.raises(scout.ScoutError, match="key refused"):
        scout.run_scout(CAMPAIGN, locations=[("B", 1.0, 1.0)], categories=[("Plumber", "plumber")])
    assert tracker.get_places_answer(scout._request_key(scout._request_body(1.0, 1.0, "plumber", 2000))) is None


# ---- analyzer ----------------------------------------------------------------

def place(**kw):
    return {"id": "p", "displayName": {"text": "Example Pipes"}, "_category": "Plumber", "_suburb": "Bristol", **kw}


def test_no_website_few_reviews_no_phone_is_the_hottest_lead():
    lead = analyzer.score_place(place(userRatingCount=2), "none")
    assert lead["score"] == 35 + 20 + 15 and "no website" in lead["gaps"]


def test_a_strong_footprint_scores_low():
    lead = analyzer.score_place(place(userRatingCount=120, nationalPhoneNumber="0117 496 0000"), "live", True)
    assert lead["score"] == 0 and lead["gaps"] == []


def test_closed_businesses_are_dropped():
    assert analyzer.score_place(place(businessStatus="CLOSED_PERMANENTLY")) == {}


def test_gap_phrases_contain_no_digits_so_they_are_safe_for_a_prompt():
    lead = analyzer.score_place(place(userRatingCount=3), "none")
    assert not any(ch.isdigit() for g in lead["gaps"] for ch in g)
    assert set(lead["gaps"]) <= analyzer.KNOWN_GAPS


def test_check_website_statuses():
    class R:
        def __init__(self, code, text=""): self.status_code, self.text = code, text
    assert analyzer.check_website(None) == ("none", False)
    assert analyzer.check_website("https://x.example.org", lambda u, **k: R(404)) == ("down", False)
    assert analyzer.check_website("https://x.example.org", lambda u, **k: R(200, "Book online now")) == ("live", True)
    def boom(u, **k): raise ConnectionError()
    assert analyzer.check_website("https://x.example.org", boom) == ("down", False)


def test_analyze_places_filters_by_floor_and_sorts_best_first():
    places = [place(id="a", websiteUri="https://a.example.org", userRatingCount=500, nationalPhoneNumber="1"),
              place(id="b"), place(id="c", websiteUri="https://c.example.org", userRatingCount=3)]
    class R:
        status_code, text = 200, "hello"
    leads = analyzer.analyze_places(places, min_score=30, get=lambda u, **k: R())
    assert [l["place_id"] for l in leads] == ["b", "c"]


# ---- email finder ------------------------------------------------------------

class Page:
    def __init__(self, text, code=200): self.text, self.status_code = text, code


def pages(mapping):
    return lambda url, **k: mapping.get(url, Page("", 404))


def test_mailto_beats_a_bare_address_and_junk_is_skipped():
    html = 'logo@2x.png noreply@shop.example.org <a href="mailto:owner@examplepipes.example.org">mail</a> web@designer.example.net'
    assert emailfinder.extract_emails(html)[0] == "owner@examplepipes.example.org"
    assert "logo@2x.png" not in emailfinder.extract_emails(html)
    assert "noreply@shop.example.org" not in emailfinder.extract_emails(html)


def test_contact_page_is_tried_when_the_home_page_has_nothing():
    got = emailfinder.find_contact_email("https://examplepipes.example.org",
                                         get=pages({"https://examplepipes.example.org": Page("hi"),
                                                    "https://examplepipes.example.org/contact": Page("info@examplepipes.example.org")}))
    assert got == "info@examplepipes.example.org"


def test_own_domain_only_ignores_the_web_designers_credit():
    html = "web@designer.example.net info@examplepipes.example.org"
    got = emailfinder.find_contact_email("https://www.examplepipes.example.org", own_domain_only=True,
                                         get=pages({"https://www.examplepipes.example.org": Page(html)}))
    assert got == "info@examplepipes.example.org"
    assert emailfinder.find_contact_email("https://other.example.com", own_domain_only=True,
                                          get=pages({"https://other.example.com": Page(html)})) == ""


def test_no_website_or_errors_give_an_empty_string():
    assert emailfinder.find_contact_email("") == ""
    def boom(url, **k): raise ConnectionError()
    assert emailfinder.find_contact_email("https://x.example.org", get=boom) == ""


@pytest.mark.parametrize("addr,business", [("owner@examplepipes.example.org", True), ("someone@yahoo.co.uk", False),
                                           ("someone@outlook.com", False), ("a@icloud.com", False), ("", False), ("nope", False)])
def test_free_mail_inboxes_are_not_business_addresses(addr, business):
    assert emailfinder.is_business_email(addr) is business
