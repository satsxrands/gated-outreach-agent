"""The language model behind the writer and the reply classifier.

Everything else takes a `Model` (anything with `complete(system, prompt, max_tokens)`),
so tests and offline evals use a stub and never need a key. The model id comes from the
ANTHROPIC_MODEL environment variable.
"""
import os
from typing import Optional, Protocol

DEFAULT_MODEL = "claude-haiku-4-5"


class Model(Protocol):
    def complete(self, system: str, prompt: str, max_tokens: int = 700) -> str: ...


class AnthropicModel:
    """The live model. The SDK is imported lazily so importing this package needs no key."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model or os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL)
        self._client = None

    def complete(self, system: str, prompt: str, max_tokens: int = 700) -> str:
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic(api_key=self.api_key)
        msg = self._client.messages.create(model=self.model, max_tokens=max_tokens, system=system,
                                           messages=[{"role": "user", "content": prompt}])
        return msg.content[0].text
