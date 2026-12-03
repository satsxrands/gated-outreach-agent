"""GcsState (against a fake bucket) and LocalStore must obey the same generation rules."""
import pytest

from fake_gcs import FakeBucket
from gated_outreach.gcs_state import GcsState, LockHeld, StaleObject
from gated_outreach.store import LocalStore, open_store


@pytest.fixture(params=["gcs", "local"])
def store(request, tmp_path):
    return GcsState(FakeBucket()) if request.param == "gcs" else LocalStore(tmp_path / "state")


def test_pull_of_a_missing_object_returns_zero_and_writes_nothing(store, tmp_path):
    assert store.pull("outreach.db", tmp_path / "out.db") == 0
    assert not (tmp_path / "out.db").exists()


def test_push_then_pull_round_trips(store, tmp_path):
    src = tmp_path / "a.db"; src.write_bytes(b"v1")
    g1 = store.push("outreach.db", src, 0)
    assert g1 > 0
    assert store.pull("outreach.db", tmp_path / "b.db") == g1
    assert (tmp_path / "b.db").read_bytes() == b"v1"


def test_second_writer_with_a_stale_generation_is_refused(store, tmp_path):
    src = tmp_path / "a.db"; src.write_bytes(b"base")
    base = store.push("outreach.db", src, 0)
    src.write_bytes(b"writer A")
    store.push("outreach.db", src, base)
    src.write_bytes(b"writer B")
    with pytest.raises(StaleObject):
        store.push("outreach.db", src, base)
    store.pull("outreach.db", tmp_path / "now.db")
    assert (tmp_path / "now.db").read_bytes() == b"writer A"


def test_create_only_push_refuses_an_existing_object(store, tmp_path):
    src = tmp_path / "a.db"; src.write_bytes(b"x")
    store.push("outreach.db", src, 0)
    with pytest.raises(StaleObject):
        store.push("outreach.db", src, 0)


def test_json_round_trip_and_stale_write(store):
    assert store.read_json("runs/r/decisions.json") == (None, 0)
    g = store.write_json("runs/r/decisions.json", {"a": 1}, 0)
    assert store.read_json("runs/r/decisions.json") == ({"a": 1}, g)
    store.write_json("runs/r/decisions.json", {"a": 2}, g)
    with pytest.raises(StaleObject):
        store.write_json("runs/r/decisions.json", {"a": 3}, g)


def test_lock_is_exclusive_until_released(store):
    g = store.acquire_lock("locks/r", "exec-1")
    with pytest.raises(LockHeld, match="exec-1"):
        store.acquire_lock("locks/r", "exec-2")
    store.release_lock("locks/r", g)
    store.acquire_lock("locks/r", "exec-2")


def test_list_names_by_prefix(store, tmp_path):
    store.write_json("runs/a/decisions.json", {}, 0)
    store.write_json("locks/a", {}, 0)
    assert store.list_names("runs/") == ["runs/a/decisions.json"]


def test_local_store_refuses_names_that_escape_its_root(tmp_path):
    with pytest.raises(ValueError):
        LocalStore(tmp_path / "s").write_json("../escape.json", {}, 0)


def test_open_store_is_local_without_a_bucket_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTREACH_STATE_DIR", str(tmp_path / "x"))
    assert isinstance(open_store(), LocalStore)
