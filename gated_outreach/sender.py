"""Sender: one email at a time through Resend, safe by default.

  * DRY_RUN is ON unless DRY_RUN=0 is set: nothing is sent, the email is printed.
  * OUTREACH_TEST_RECIPIENT redirects every send to one address you own, with the real
    recipient shown in the subject, so a full live run can be rehearsed without
    contacting anyone.
  * Every send carries an idempotency key; Resend treats a repeat within 24 hours as the
    same send, which is what makes a crash-and-retry safe.
  * No dash reaches a recipient: no_dash runs here, after the review hash was checked.
"""
import os
from dataclasses import dataclass
from typing import Callable

from .campaigns.base import Campaign
from .no_dash import no_dash


@dataclass(frozen=True)
class SendOutcome:
    ok: bool
    resend_id: str = ""
    error: str = ""


def dry_run_enabled() -> bool:
    """True unless DRY_RUN is explicitly set to 0, false or no."""
    return os.environ.get("DRY_RUN", "1").strip().lower() not in ("0", "false", "no")


def send_once(*, to: str, subject: str, body: str, campaign: Campaign, idempotency_key: str,
              dry_run: bool = True, test_recipient: str = "", api_key: str = "", client=None) -> SendOutcome:
    """One send. `dry_run` defaults to True: a caller must opt in to a real send."""
    if not idempotency_key:
        raise ValueError("send_once requires an idempotency_key")
    subject = " ".join(no_dash(subject).split())
    body = no_dash(body)
    real_to = to
    if test_recipient:
        to, subject = test_recipient, f"[test for {real_to}] {subject}"
    if dry_run:
        print(f"\n{'=' * 60}\n[DRY RUN] TO:       {to}\n[DRY RUN] FROM:     {campaign.sender_name} "
              f"<{campaign.sender_email}>\n[DRY RUN] REPLY-TO: {campaign.reply_to}\n"
              f"[DRY RUN] SUBJECT:  {subject}\n[DRY RUN] BODY:\n{body}\n{'=' * 60}")
        return SendOutcome(ok=True, resend_id="dry-run")
    api_key = api_key or os.environ.get("RESEND_API_KEY", "")
    if not api_key:
        return SendOutcome(ok=False, error="RESEND_API_KEY is not set")
    import resend
    previous = resend.api_key
    resend.api_key = api_key
    params = {"from": f"{campaign.sender_name} <{campaign.sender_email}>", "to": [to],
              "subject": subject, "text": body, "reply_to": campaign.reply_to}
    try:
        result = (client or resend.Emails).send(params, {"idempotency_key": idempotency_key})
    except Exception as e:
        return SendOutcome(ok=False, error=f"{type(e).__name__}: {e}")
    finally:
        resend.api_key = previous
    resend_id = (result or {}).get("id", "")
    if not resend_id:
        return SendOutcome(ok=False, error=f"no id in Resend response: {result!r}")
    return SendOutcome(ok=True, resend_id=resend_id)


def make_send(campaign: Campaign, *, dry_run: bool, test_recipient: str = "",
              client=None) -> Callable[[dict, str, str, str], SendOutcome]:
    """The `Deps.send` callable: (draft, subject, body, idempotency_key) -> SendOutcome."""
    def send(draft: dict, subject: str, body: str, key: str) -> SendOutcome:
        return send_once(to=draft["email"], subject=subject, body=body, campaign=campaign,
                         idempotency_key=key, dry_run=dry_run, test_recipient=test_recipient, client=client)
    return send
