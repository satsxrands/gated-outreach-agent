"""Outside text (a Places name, a scraped page, an item title) made safe to handle.

Outside text never reaches the model. Code puts it into the email afterwards, after
passing it through these helpers, so nothing a stranger wrote can instruct the model.
"""
import re

_CONTROL = re.compile(r"[\x00-\x1f\x7f<>]")
_PLAIN_NAME = re.compile(r"^[\w&'.,() ]{1,40}$")


def clean_text(raw, cap: int) -> str:
    """Control characters and line breaks removed, angle brackets removed so the text
    cannot close a markup tag, whitespace collapsed, length capped."""
    return " ".join(_CONTROL.sub(" ", str(raw or "")).split())[:cap]


def greeting_name(raw) -> str:
    """The business name for "Hi <name>," only when it reads like a plain name: at most
    40 characters of letters, digits, spaces and & ' . , ( ). Anything longer or odder
    (an SEO-stuffed listing, a link, an instruction) gets "there" instead."""
    name = clean_text(raw, 100)
    return name if _PLAIN_NAME.match(name) and " - " not in name else "there"
