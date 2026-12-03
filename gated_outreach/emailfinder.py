"""Email finder: looks for a contact address on a business's own website.

Checks the home page, /contact, /contact-us and /about. A mailto: link beats a bare
address in the text. Asset file names, no-reply style addresses and free-mail inboxes
(a personal inbox of a natural person, a higher legal risk for unsolicited mail) are
skipped. With `own_domain_only` only an address on the site's own domain is accepted,
because a web designer's credit address is often listed first.
"""
import re
from typing import Callable

from .safe_fetch import safe_get

PATHS = ["", "/contact", "/contact-us", "/about"]
_MAILTO = re.compile(r"mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})")
_ANY = re.compile(r"\b([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})\b")
_ASSET = re.compile(r"\.(?:png|jpe?g|gif|svg|webp|avif|bmp|ico|tiff?|css|js|json|pdf|webm|woff2?)$", re.I)
_NOT_CONTACT_LOCALS = {"noreply", "no-reply", "donotreply", "test", "wordpress", "sentry", "privacy"}
_PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net", "domain.com", "email.com"}
# Matched on the domain's first label, so "yahoo.co.uk" and "yahoo.com" are both caught.
FREEMAIL_PROVIDERS = {"gmail", "googlemail", "yahoo", "ymail", "hotmail", "outlook", "live", "msn",
                      "icloud", "me", "aol", "protonmail", "proton", "mail", "gmx"}


def not_a_contact(email: str) -> bool:
    """A no-reply style local part, a form-plugin address, or a template placeholder domain."""
    local, _, domain = email.lower().partition("@")
    return local in _NOT_CONTACT_LOCALS or "wpcf7" in local or domain in _PLACEHOLDER_DOMAINS


def is_business_email(email: str) -> bool:
    """True only for a business-domain address, not a personal free-mail inbox."""
    if not email or "@" not in email:
        return False
    return email.rsplit("@", 1)[1].strip().lower().split(".")[0] not in FREEMAIL_PROVIDERS


def site_domain(url: str) -> str:
    host = re.sub(r"^https?://", "", (url or "").lower()).split("/")[0].split(":")[0]
    return ".".join(host.split(".")[-2:]) if host else ""


def extract_emails(html: str) -> list:
    """Candidate addresses in a page, mailto: links first, deduplicated, junk removed."""
    found = [e for e in _MAILTO.findall(html) if not _ASSET.search(e)]
    found += [e for e in _ANY.findall(html) if not _ASSET.search(e) and not not_a_contact(e)]
    return list(dict.fromkeys(found))


def find_contact_email(website: str, own_domain_only: bool = False, get: Callable = safe_get) -> str:
    """The best contact address found on the website, or "" when there is none."""
    if not website:
        return ""
    own = site_domain(website)
    for path in PATHS:
        try:
            r = get(website.rstrip("/") + path, timeout=8, allow_redirects=True)
            if r.status_code >= 400:
                continue
            candidates = extract_emails(r.text)
        except Exception:
            continue
        for e in candidates:
            if not_a_contact(e):
                continue
            if own_domain_only and site_domain("https://" + e.rsplit("@", 1)[1]) != own:
                continue
            return e
    return ""
