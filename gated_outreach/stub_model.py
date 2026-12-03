"""A deterministic stand-in for the language model, so tests and the offline evals run
anywhere with no key. It records every prompt it was given, so a test can assert that
outside text never reached the model."""
from typing import Optional

CANNED_BODY = (
    "I noticed your business is hard to find online.\n\n"
    "We build simple, fast websites with a contact form and your services listed clearly, so "
    "customers can reach you without searching around.\n\n"
    "Would a short call to see an example be useful?"
)
CANNED_BODY_WITH_ITEMS = (
    "There are open jobs that match your trade right now:\n[ITEMS]\n\n"
    "We build simple, fast websites with a contact form and your services listed clearly, so "
    "customers can reach you without searching around.\n\n"
    "Would a short call to see an example be useful?"
)


class StubModel:
    """Writer calls get a canned email (or `reply`, verbatim, to simulate a misbehaving
    model). Classifier calls get `label`, "OTHER" by default."""

    def __init__(self, reply: Optional[str] = None, label: str = "OTHER"):
        self.reply, self.label = reply, label
        self.prompts = []

    def complete(self, system: str, prompt: str, max_tokens: int = 700) -> str:
        self.prompts.append(f"{system}\n{prompt}")
        if system.startswith("Classify the intent"):
            return self.label
        if self.reply is not None:
            return self.reply
        body = CANNED_BODY_WITH_ITEMS if "on its own" in prompt else CANNED_BODY
        return f"SUBJECT: A simple website for your business\n---\n{body}"
