"""Scout: finds target businesses with the Google Places API (New).

Every answer is cached in SQLite and replayed until it is SCOUT_REFRESH_DAYS old, because
Google bills each search and the same circle and type returns the same answer.
A missing or refused key fails the run loudly instead of returning an empty list.
"""
import hashlib
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import requests

from . import tracker
from .campaigns.base import Campaign


class ScoutError(RuntimeError):
    """The scout could not search. Raised rather than returning [] so a missing or
    refused key fails the run visibly."""


PLACES_URL = "https://places.googleapis.com/v1/places:searchNearby"
FIELD_MASK = ("places.id,places.displayName,places.formattedAddress,places.nationalPhoneNumber,"
              "places.websiteUri,places.rating,places.userRatingCount,places.businessStatus")
DEFAULT_REFRESH_DAYS = 90


def _api_key() -> str:
    return os.environ.get("GOOGLE_PLACES_API_KEY", "")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refresh_days() -> int:
    return int(os.environ.get("SCOUT_REFRESH_DAYS", DEFAULT_REFRESH_DAYS))


def _request_body(lat: float, lng: float, place_type: str, radius: int) -> dict:
    return {"includedTypes": [place_type], "maxResultCount": 20,
            "locationRestriction": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": radius}}}


def _request_key(body: dict) -> str:
    """Identity of a Places request: the body plus the field mask. Any change to either
    is a different request and never reuses an old answer."""
    return hashlib.sha256(json.dumps({"url": PLACES_URL, "mask": FIELD_MASK, "body": body},
                                     sort_keys=True).encode()).hexdigest()


def _reason(resp) -> str:
    try:
        err = resp.json().get("error", {})
        return f"{err.get('status', '')} {err.get('message', '')}".strip() or resp.text[:300]
    except (ValueError, AttributeError):
        return resp.text[:300]


def _search_nearby(lat: float, lng: float, place_type: str, radius: int = 2000) -> List[dict]:
    headers = {"Content-Type": "application/json", "X-Goog-Api-Key": _api_key(), "X-Goog-FieldMask": FIELD_MASK}
    resp = requests.post(PLACES_URL, json=_request_body(lat, lng, place_type, radius), headers=headers, timeout=15)
    if resp.status_code >= 400:
        raise ScoutError(f"Places HTTP {resp.status_code}: {_reason(resp)}")
    return resp.json().get("places", [])


def _stored_or_search(lat: float, lng: float, place_type: str, radius: int = 2000):
    """(places, stored_at) from the cache when the stored answer is fresh, else
    (places, None) from Google, saved for the next run. A failed search saves nothing."""
    key = _request_key(_request_body(lat, lng, place_type, radius))
    stored = tracker.get_places_answer(key)
    if stored is not None and _now() - stored[0] < timedelta(days=_refresh_days()):
        return stored[1], stored[0]
    if not _api_key():
        raise ScoutError("GOOGLE_PLACES_API_KEY is not set, so every Places search would be refused")
    places = _search_nearby(lat, lng, place_type, radius)
    tracker.save_places_answer(key, places, _now())
    return places, None


def run_scout(campaign: Campaign, locations: Optional[list] = None, categories: Optional[list] = None) -> List[dict]:
    """Search every location x category. Returns raw place dicts with `_category` and
    `_suburb` added."""
    locations = locations or campaign.locations
    categories = categories or campaign.categories
    seen, results = set(), []
    searches = failures = cached = 0
    first_error = ""
    for loc_name, lat, lng in locations:
        for label, place_type in categories:
            try:
                places, stored_at = _stored_or_search(lat, lng, place_type)
            except Exception as e:
                searches += 1
                failures += 1
                first_error = first_error or str(e)
                print(f"[scout] {loc_name} / {label}: ERROR {e}")
                continue
            new = 0
            for p in places:
                pid = p.get("id", "")
                if pid and pid not in seen:
                    seen.add(pid)
                    p["_category"], p["_suburb"] = label, loc_name
                    results.append(p)
                    new += 1
            if stored_at is None:
                searches += 1
                time.sleep(0.2)   # stay within QPS limits
            else:
                cached += 1
            print(f"[scout] {loc_name} / {label}: {new} new" + (" (cached)" if stored_at else ""))
    if searches and failures == searches:
        raise ScoutError(f"all {searches} Places searches failed; first error: {first_error}")
    print(f"[scout] {searches} searches sent, {cached} answered from the cache, {len(results)} unique places")
    return results
