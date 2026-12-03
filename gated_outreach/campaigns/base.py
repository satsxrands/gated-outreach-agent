"""Campaign abstraction: one outreach pipeline serving any number of offers.

A Campaign is pure configuration. It holds no I/O and no secrets. The pipeline reads it
to decide which Google Places categories and locations to scout, what the writer may say,
who the mail is from, and which links and addresses the guard will allow in the text.
"""
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class Campaign:
    key: str                         # short id, also the prefix of every run id
    label: str                       # human name
    categories: list                 # [(display_label, google_places_type)]
    locations: list                  # [(name, latitude, longitude)]
    category_context: dict           # {category_label: {pain, offer, cta}}
    default_context: dict            # fallback for unlisted categories
    sender_name: str                 # display name in the From header
    sender_email: str                # From address (a verified sending domain)
    reply_to: str                    # where replies land
    signoff: str                     # inserted by code, never written by the model
    optout_line: str                 # inserted by code, required in every email
    site_domain: str                 # the only domain the email may link to
    allowed_emails: tuple = ()       # the only addresses the email may contain
    min_score: int = 30              # targeting floor for the scorer
    max_words: int = 160             # cap on the model-written part
    enricher: Optional[Any] = None   # an Enricher (see enrichers.py), or None

    def context_for(self, category: str) -> dict:
        """Pain, offer and call to action for a category, or the default."""
        return self.category_context.get(category, self.default_context)
