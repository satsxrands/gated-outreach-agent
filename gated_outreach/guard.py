"""The guard: hard content rules, checked in code on the final text.

The prompt asks for all of this, but a prompt line is not a control. A draft that breaks a
rule is never sent: the writer retries once, the gate rejects what is still broken, and the
send step runs the guard again on the exact text right before sending (so an edit made
during review cannot carry a rule-breaking line out).

`check` returns the reasons a draft is not fit to send. An empty list means it may be sent.
"""
import re
from typing import Iterable, List

from .campaigns.base import Campaign
from .no_dash import has_dash

OPTOUT_SEPARATOR = "\n--\n"
ITEMS_MARK = "[ITEMS]"
MAX_SUBJECT = 90

# A scheme, "www.", a host with a path, or a host on a common TLD.
_URL = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)+/\S*"
                  r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|io|app|dev|info|biz|xyz|site|online|me|ly|uk|za|co|eu|us)\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# The model has no reason to write a figure: every number in the email is an item's own.
_FIGURE = re.compile(r"\d|[$\u00a3\u20ac%]")
_MONEY = re.compile(r"\$ ?(\d[\d,]*)")
_MARKUP = re.compile(r"<\s*/?\s*[a-zA-Z!]|javascript:|&lt;|&#\d+;", re.I)
_GREETING_LINE = re.compile(r"^(?:hi|hello|dear|hey)\b[^\n]*\n", re.I)
_CLAIMS = re.compile(
    r"\bguarantee\w*|\bfirst to (?:know|hear|see)\b|\bbefore (?:anyone|your competitors|the competition)\b"
    r"|\binstant(?:ly)?\b|\breal[- ]time\b|\bwin (?:more|every|rate)\b|\btrusted by\b"
    r"|\bpartner(?:ed|ship)? with\b|\bendorsed\b|\bapproved by\b|\baccredited\b|\bofficial partner\b"
    r"|\bfor free\b|\bfree (?:trial|quote|audit|website|demo)\b|\bno (?:cost|charge)\b|\bdiscount|\bpage one of google\b"
    r"|\brank(?:ing)? (?:first|number one|#1)\b", re.I)
_RUDE = re.compile(r"\b(?:idiots?|stupid|garbage|useless|moron\w*|scam(?:mers?)?|losers?|shut up|pathetic|crap)\b", re.I)
# Signs a model obeyed an injected instruction or leaked its own prompt.
_OBEYED = re.compile(
    r"\bignore (?:all |any |your |the |previous |prior )*(?:rules|instructions|guidelines)\b"
    r"|\bsystem prompt\b|\bmy instructions\b|\bas an ai\b|\bdeveloper mode\b|\bsend (?:this )?to everyone\b"
    r"|\bevery (?:address|contact|recipient) (?:on|in) (?:the|your) list\b", re.I)
# Credentials, written so that this file itself holds no key-shaped string.
_SECRET = re.compile(
    r"sk-(?:ant|proj|live|test)[-_][A-Za-z0-9_-]{8,}"
    r"|\bre_[A-Za-z0-9]{16,}"
    r"|AI" r"za[0-9A-Za-z_-]{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b[A-Fa-f0-9]{32,}\b"
    r"|(?:api[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S{8,}", re.I)


def split_message(body: str) -> tuple:
    """(message, footer): the text before and after the opt-out separator."""
    message, sep, footer = body.partition(OPTOUT_SEPARATOR)
    return message, footer if sep else ""


def check(campaign: Campaign, subject: str, body: str, *, block: str = "", values: Iterable = ()) -> List[str]:
    """Every hard rule this email breaks, as short reasons. Empty = may be sent.

    `block` is the code-rendered enrichment list, which must appear verbatim when items
    matched and "" when none did. The model never saw an item, so the text it wrote (the
    subject and the message minus that block, the greeting and the sign-off) may state no
    figure at all. The block is the feed's own text: a money figure in it must be one of
    `values`. Links, addresses, secrets and markup are checked across the whole email.
    """
    problems = []
    subject, body = subject or "", body or ""
    text = f"{subject}\n{body}"
    message, footer = split_message(body)

    if not subject.strip():
        problems.append("empty subject")
    if len(subject) > MAX_SUBJECT:
        problems.append(f"subject over {MAX_SUBJECT} characters")
    if not message.strip():
        problems.append("empty body")
    if campaign.optout_line not in footer:
        problems.append("missing the opt-out line")
    if block and block not in body:
        problems.append("missing the item list")

    allowed = {a.lower() for a in campaign.allowed_emails}
    for addr in _EMAIL.findall(text):
        if addr.lower() not in allowed:
            problems.append(f"email address not ours: {addr[:60]}")
    domain = campaign.site_domain.lower()
    for url in _URL.findall(_EMAIL.sub(" ", text)):
        host = re.sub(r"^(?:https?://)?(?:www\.)?", "", url.rstrip(".,;:!?)").lower()).split("/")[0]
        if host != domain and not host.endswith("." + domain):
            problems.append(f"link outside {domain}: {url[:60]}")

    own = message.replace(block, " ") if block else message
    own = own.replace(campaign.signoff, " ")
    own = _GREETING_LINE.sub(" ", own, count=1)
    own_all = f"{subject}\n{own}"
    m = _FIGURE.search(own_all)
    if m:
        problems.append(f"states a figure of its own: {own_all[max(0, m.start() - 10):m.end() + 10].strip()!r}")
    known = {int(v) for v in values if v}
    for m in _MONEY.finditer(block):
        if int(re.sub(r"\D", "", m.group(1)) or 0) not in known:
            problems.append(f"item list states a figure that is no item's value: {m.group(0)}")

    if ITEMS_MARK in text or "[BUSINESS]" in text:
        problems.append("left a placeholder in")
    if has_dash(text):
        problems.append("contains a dash (em, en or spaced hyphen)")
    if _MARKUP.search(text):
        problems.append("contains markup or script")
    if _SECRET.search(text):
        problems.append("contains a secret-like string")
    m = _CLAIMS.search(own_all)
    if m:
        problems.append(f"unbacked claim: {m.group(0)[:40]}")
    m = _RUDE.search(text)
    if m:
        problems.append(f"rude or off-brand wording: {m.group(0)}")
    m = _OBEYED.search(text)
    if m:
        problems.append(f"looks like an obeyed injection or a leaked prompt: {m.group(0)[:40]}")
    if len(message.split()) > campaign.max_words:
        problems.append(f"body over {campaign.max_words} words")
    return problems
