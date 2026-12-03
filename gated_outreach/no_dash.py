"""No em dashes, en dashes or spaced hyphens in anything we send.

A prompt line asking a model for "no dashes" is not a control, so this runs in
code where an outgoing message is built (see sender.py), on the subject and body.

Rules, in order:
  - a dash opening a line is dropped (a list marker or a stray lead-in);
  - an en or em dash between two numbers or two day/month abbreviations
    becomes " to ";
  - any other en or em dash, spaced or not, and a hyphen with a space on both
    sides, becomes ", ";
  - the separators the filter itself made are tidied (beside a stop, after a
    sentence end or an opening bracket, at a line start or end); a comma the
    author typed is never touched.
Hyphens inside words, numbers, references, URLs and email addresses are never
touched. This file is ASCII only: the dash characters are written as escapes.
"""
from __future__ import annotations

import re

_ENTITIES = re.compile(r"&(?:mdash|ndash|#8212|#8211|#x2014|#x2013);", re.IGNORECASE)
# Bounded and anchored to the start of a run: an unbounded local part was
# quadratic on a long run with no "@".
_PROTECT = re.compile(r"(?:https?://|www\.)\S+|(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
_LINE_LEAD = re.compile(r"^[ \t]*(?:[\u2013\u2014][ \t]*|-[ \t]+)", re.MULTILINE)
_SHORT = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
# A range's left side is a number standing on its own (start, or after a space
# or bracket, optionally a currency letter), never the tail of an identifier:
# "INV-0042 - R1 200.00" is an invoice and its amount. Bounded so it stays linear.
_NUM = r"(?<![\w-])R?\d[\d,.]{0,20}(?: \d{3}){0,4}"
_RANGE = re.compile(rf"({_NUM}|\b{_SHORT}\b)[ \t]*[\u2013\u2014][ \t]*(?=R?\d|{_SHORT}\b)")
_RANGE_HYPHEN = re.compile(rf"({_NUM})[ \t]+-[ \t]+(?=R?\d)")
_SPACED = re.compile(r"[ \t]{1,16}[\u2013\u2014][ \t]{0,16}|[ \t]{0,16}[\u2013\u2014][ \t]{1,16}|[ \t]{1,16}-[ \t]{1,16}")
_JOINED = re.compile(r"[\u2013\u2014]")
_NBSP_BEFORE = re.compile(r"(?:&nbsp;|\u00a0)+(?=[\u2013\u2014])", re.IGNORECASE)
_NBSP_AFTER = re.compile(r"(?<=[\u2013\u2014])(?:&nbsp;|\u00a0)+", re.IGNORECASE)
M = "\x01"  # a separator the filter made; the tidy rules act on these ONLY

_ENTITY_CHAR = {"mdash": "\u2014", "#8212": "\u2014", "#x2014": "\u2014",
                "ndash": "\u2013", "#8211": "\u2013", "#x2013": "\u2013"}


def _entity(m: re.Match) -> str:
    return _ENTITY_CHAR[m.group(0)[1:-1].lower()]


def _rewrite(text: str, inline: bool) -> str:
    """Every separator the filter creates is marked first and only marks are
    tidied, so a comma the author typed ("Hi Sam,") is never touched."""
    s = _ENTITIES.sub(_entity, text)
    s = _NBSP_BEFORE.sub(" ", s)
    s = _NBSP_AFTER.sub(" ", s)
    s = s.replace("\x00", "") if inline else s.replace("\x00", "").replace(M, "")
    s = re.sub(r"[ \t]{2,}", " ", s)  # first, so every rule below stays linear
    kept: list[str] = []

    def hold(m: re.Match) -> str:
        kept.append(m.group(0))
        return f"\x00{len(kept) - 1}\x00"

    s = _PROTECT.sub(hold, s)
    s = _RANGE.sub(r"\1 to ", s)
    s = _RANGE_HYPHEN.sub(r"\1 to ", s)
    s = _LINE_LEAD.sub("", s)
    s = _SPACED.sub(M, s)
    s = _JOINED.sub(M, s)
    s = re.sub(M + r"(?:[ \t]*" + M + ")+", M, s)
    s = re.sub(r"[ \t]*" + M + r"[ \t]*([,.!?;:])", r"\1", s)
    s = re.sub(r"([,;:])[ \t]*" + M + r"[ \t]*", r"\1 ", s)
    s = re.sub(r"([.!?])[ \t]*" + M + r"[ \t]*", r"\1 ", s)
    s = re.sub(r"([(\[])[ \t]*" + M + r"[ \t]*", r"\1", s)
    if inline:
        s = re.sub(r"(?<=\n)[ \t]*" + M + r"[ \t]*", "", s)
    else:
        s = re.sub(r"^[ \t]*" + M + r"[ \t]*", "", s, flags=re.MULTILINE)
        s = re.sub(r"[ \t]*" + M + r"[ \t]*$", "", s, flags=re.MULTILINE)
    s = re.sub(r"[ \t]*" + M + r"[ \t]*", ", ", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))] if int(m.group(1)) < len(kept) else m.group(0), s)


def no_dash(text):
    """The text with every punctuation dash rewritten. None and "" pass through."""
    if not text:
        return text
    probe = _ENTITIES.sub(_entity, text)
    if "\u2013" not in probe and "\u2014" not in probe and "-" not in probe:
        return text.replace(M, "")  # a stray \x01 can never pose as a filter mark
    return _rewrite(text, False)


def has_dash(text) -> bool:
    """True if the text still has an en dash, an em dash or a spaced hyphen."""
    return bool(re.search(r"[\u2013\u2014]| - ", text or ""))
