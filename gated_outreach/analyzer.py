"""Analyzer: scores how weak each business's online footprint is.

Higher score = weaker presence = better prospect for a web studio. The gaps it reports are
fixed phrases written here, never scraped text, so they are safe to put in a prompt.
"""
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Tuple


from .safe_fetch import safe_get

# The only gap phrases a lead may carry into a prompt (see writer.build_prompt).
KNOWN_GAPS = {"no website", "website could not be found", "no online booking",
              "very few Google reviews", "no Google reviews", "no phone listed"}

BOOKING_KEYWORDS = ["book online", "book appointment", "online booking", "schedule", "calendly"]


def check_website(url: Optional[str], get=safe_get) -> Tuple[str, bool]:
    """One HTTP fetch. Returns (web_status, has_booking), web_status 'none' | 'down' | 'live'."""
    if not url:
        return "none", False
    try:
        r = get(url, timeout=5, allow_redirects=True)
        if r.status_code >= 400:
            return "down", False
        text = r.text.lower()
        return "live", any(kw in text for kw in BOOKING_KEYWORDS)
    except Exception:
        return "down", False


def score_place(place: dict, web_status: str = "none", has_booking: bool = False) -> dict:
    """A lead dict for one Places result, or {} for a closed business.

    Footprint score, 0 to 100:
      +35 no website, +20 website is down, +10 live site with no online booking
      +20 fewer than 10 reviews, +8 fewer than 30 reviews
      +15 no phone number listed
    """
    if place.get("businessStatus") == "CLOSED_PERMANENTLY":
        return {}
    reviews = place.get("userRatingCount", 0)
    phone = place.get("nationalPhoneNumber")
    score, gaps = 0, []
    if web_status == "none":
        score += 35
        gaps.append("no website")
    elif web_status == "down":
        score += 20
        gaps.append("website could not be found")
    elif not has_booking:
        score += 10
        gaps.append("no online booking")
    if reviews < 10:
        score += 20
        gaps.append("very few Google reviews" if reviews else "no Google reviews")
    elif reviews < 30:
        score += 8
    if not phone:
        score += 15
        gaps.append("no phone listed")
    return {
        "place_id": place.get("id", ""), "name": place.get("displayName", {}).get("text", ""),
        "category": place.get("_category", ""), "suburb": place.get("_suburb", ""),
        "address": place.get("formattedAddress", ""), "phone": phone or "",
        "website": place.get("websiteUri") or "", "web_status": web_status, "has_booking": has_booking,
        "rating": place.get("rating", 0), "reviews": reviews, "gaps": gaps, "score": score,
    }


def analyze_places(places: List[dict], min_score: int = 30, get=safe_get) -> List[dict]:
    """Check every website concurrently, score, keep leads at or above `min_score`,
    best first."""
    def fetch(place):
        return check_website(place.get("websiteUri"), get)

    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(fetch, places))
    leads = []
    for place, (web_status, has_booking) in zip(places, statuses):
        lead = score_place(place, web_status, has_booking)
        if lead and lead["score"] >= min_score:
            leads.append(lead)
    leads.sort(key=lambda x: x["score"], reverse=True)
    print(f"[analyzer] {len(leads)} of {len(places)} places scored {min_score} or more")
    return leads
