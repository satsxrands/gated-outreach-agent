"""The one example campaign: a made-up web studio offering simple websites to local trades.

Every name, address and link here is fictional (example.com is reserved for documentation).
Copy this file to make a campaign of your own, then register it in campaigns/__init__.py.
"""
from pathlib import Path

from ..enrichers import OpenItemsEnricher
from .base import Campaign

CATEGORIES = [
    ("Plumber", "plumber"),
    ("Electrician", "electrician"),
    ("Painter", "painter"),
]

# Example search areas as (name, latitude, longitude). Replace with your own.
LOCATIONS = [
    ("Bristol", 51.4545, -2.5879),
    ("Cardiff", 51.4816, -3.1791),
    ("Leeds", 53.8008, -1.5491),
]

_OFFER = "a simple, fast website with a contact form and the services listed clearly"

CATEGORY_CONTEXT = {
    "Plumber": {
        "pain": "customers who search for a plumber online and find nobody to call",
        "offer": _OFFER,
        "cta": "a short call to show what a website for your business could look like",
    },
    "Electrician": {
        "pain": "enquiries going to competitors who are easier to find online",
        "offer": _OFFER,
        "cta": "a short call to show what a website for your business could look like",
    },
    "Painter": {
        "pain": "a portfolio of good work that nobody can see online",
        "offer": _OFFER,
        "cta": "a short call to show what a website for your business could look like",
    },
}

DEFAULT_CONTEXT = {
    "pain": "potential customers who cannot easily find or contact you online",
    "offer": _OFFER,
    "cta": "a short call to show what a website for your business could look like",
}

EXAMPLE_STUDIO = Campaign(
    key="studio",
    label="Example Web Studio",
    categories=CATEGORIES,
    locations=LOCATIONS,
    category_context=CATEGORY_CONTEXT,
    default_context=DEFAULT_CONTEXT,
    sender_name="Alex at Example Web Studio",
    sender_email="hello@studio.example.com",
    reply_to="replies@studio.example.com",
    signoff="Alex Example\nExample Web Studio",
    optout_line="Not interested? Reply STOP and we will not email you again.",
    site_domain="studio.example.com",
    allowed_emails=("hello@studio.example.com", "replies@studio.example.com"),
    enricher=OpenItemsEnricher(Path(__file__).resolve().parents[2] / "data" / "open_tenders.json"),
)
