import pytest

from gated_outreach import runner, tracker


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    """No test may read or write a real database, checkpoint directory or environment key."""
    monkeypatch.setattr(tracker, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(runner, "CHECKPOINT_DIR", tmp_path / "runs")
    for key in ("DRY_RUN", "OUTREACH_TEST_RECIPIENT", "RESEND_API_KEY", "ANTHROPIC_API_KEY",
                "GOOGLE_PLACES_API_KEY", "OUTREACH_STATE_BUCKET", "SCOUT_REFRESH_DAYS"):
        monkeypatch.delenv(key, raising=False)
    tracker.init_db()
