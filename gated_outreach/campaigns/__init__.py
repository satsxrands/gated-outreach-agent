"""Campaign registry. Add your own campaign here."""
from .base import Campaign
from .example_studio import EXAMPLE_STUDIO

CAMPAIGNS = {EXAMPLE_STUDIO.key: EXAMPLE_STUDIO}


def get_campaign(key: str) -> Campaign:
    try:
        return CAMPAIGNS[key]
    except KeyError:
        raise SystemExit(f"unknown campaign {key!r}; known: {', '.join(sorted(CAMPAIGNS))}")
