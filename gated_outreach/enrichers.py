"""Enrichment hook: facts that code inserts into an email.

An Enricher looks at a lead and returns an Enrichment: a few matching items (for example
open tenders, job ads or permits) rendered as a text block BY CODE. The model is told only
how many items matched, never what they say, so item text cannot instruct it and every
name, figure and date in the email is the item's own. The guard checks the block is
present verbatim, and the send step re-checks that no quoted item is about to expire.

The example enricher reads a local JSON file of made-up "open tenders". Swap in any
class with an `enrich(lead) -> Enrichment` method (an HTTP API, a database query, ...).
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol

from .textsafe import clean_text


@dataclass(frozen=True)
class Enrichment:
    ids: list = field(default_factory=list)      # identifiers of the quoted items
    block: str = ""                              # code-rendered text, "" when nothing matched
    values: list = field(default_factory=list)   # whole-number money values present in the block
    closes: list = field(default_factory=list)   # ISO expiry per quoted item, re-checked before send


class Enricher(Protocol):
    def enrich(self, lead: dict, now: Optional[datetime] = None) -> Enrichment: ...


class NoEnrichment:
    """The default: nothing to insert, the email stands on the offer alone."""

    def enrich(self, lead: dict, now: Optional[datetime] = None) -> Enrichment:
        return Enrichment()


def closes_at(raw) -> Optional[datetime]:
    """An ISO date or datetime as an aware UTC datetime, or None if absent or unreadable."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


_NOT_AN_ITEM = re.compile(r"\bcancel|\bwithdraw|\baward|\baddend|\bcorrigend|\bpostpone", re.I)


def readable(item: dict) -> bool:
    """True when the title says what the work is, so it can go into an email as written:
    two whole words of three or more letters, and not a cancellation or award notice."""
    title = clean_text(item.get("title"), 160)
    words = [w for w in re.split(r"\W+", title) if len(w) >= 3 and w.isalpha()]
    return len(words) >= 2 and not _NOT_AN_ITEM.search(title)


def item_value(item: dict) -> int:
    """An item's value in whole currency units, 0 when absent or unreadable."""
    try:
        return int(float(item.get("value") or 0))
    except (TypeError, ValueError):
        return 0


def render_block(items: list) -> str:
    lines = []
    for it in items:
        close = clean_text(it.get("closes"), 10)
        value = item_value(it)
        buyer = clean_text(it.get("buyer"), 100) or "a public buyer"
        details = ", ".join(x for x in (buyer, f"${value:,}" if value else "",
                                        f"closes {close}" if close else "") if x)
        lines.append(f"* {clean_text(it.get('title'), 160)} ({details})")
    return "\n".join(lines)


class OpenItemsEnricher:
    """Matches a lead's category against a local JSON list of open items.

    Each item: {"id", "title", "buyer", "value", "closes", "categories": [...]}.
    Items that are unreadable, already closed, or closing within `min_open_days` are dropped.
    """

    def __init__(self, path, limit: int = 3, min_open_days: int = 7):
        self.items = json.loads(Path(path).read_text())
        self.limit = limit
        self.min_open_days = min_open_days

    def enrich(self, lead: dict, now: Optional[datetime] = None) -> Enrichment:
        now = now or datetime.now(timezone.utc)
        category = lead.get("category", "")
        keep = []
        for it in self.items:
            at = closes_at(it.get("closes"))
            if category not in it.get("categories", []) or not readable(it) or at is None:
                continue
            if (at - now).days < self.min_open_days:
                continue
            keep.append((at, it))
        keep.sort(key=lambda pair: pair[0])
        chosen = [it for _, it in keep[:self.limit]]
        if not chosen:
            return Enrichment()
        return Enrichment(ids=[str(it["id"]) for it in chosen], block=render_block(chosen),
                          values=[item_value(it) for it in chosen if item_value(it)],
                          closes=[str(it["closes"]) for it in chosen])
