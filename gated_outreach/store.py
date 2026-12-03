"""LocalStore: the GcsState interface on a local directory, for running on one machine.

Generations are a per-object counter kept in a sidecar file, so the same "only if it is
still that generation" rule holds locally. `open_store()` returns the GCS store when
OUTREACH_STATE_BUCKET is set and a LocalStore otherwise.
"""
import json
import os
import shutil
from pathlib import Path
from typing import List, Optional, Tuple

from .gcs_state import LockHeld, StaleObject, from_env


class LocalStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, name: str) -> Path:
        path = (self.root / name).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError(f"object name escapes the store: {name!r}")
        return path

    def _gen_path(self, name: str) -> Path:
        p = self._path(name)
        return p.with_name(p.name + ".gen")

    def _generation(self, name: str) -> int:
        g = self._gen_path(name)
        return int(g.read_text()) if g.exists() and self._path(name).exists() else 0

    def _write(self, name: str, data: bytes, generation: int) -> int:
        current = self._generation(name)
        if current != generation:
            raise StaleObject(f"{name} changed since generation {generation}; refusing to overwrite")
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self._gen_path(name).write_text(str(current + 1))
        return current + 1

    def pull(self, name: str, dest: Path) -> int:
        gen = self._generation(name)
        if gen == 0:
            return 0
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self._path(name), dest)
        return gen

    def push(self, name: str, src: Path, generation: int) -> int:
        return self._write(name, Path(src).read_bytes(), generation)

    def read_json(self, name: str) -> Tuple[Optional[dict], int]:
        gen = self._generation(name)
        return (json.loads(self._path(name).read_text()), gen) if gen else (None, 0)

    def write_json(self, name: str, data: dict, generation: int) -> int:
        return self._write(name, json.dumps(data, indent=2, sort_keys=True).encode(), generation)

    def list_names(self, prefix: str) -> List[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")
                      if p.is_file() and not p.name.endswith(".gen") and str(p.relative_to(self.root)).startswith(prefix))

    def acquire_lock(self, name: str, owner: str) -> int:
        if self._generation(name):
            raise LockHeld(f"{name} is held by {self._path(name).read_text()}. If that run is dead, "
                           f"delete the object and retry.")
        return self._write(name, owner.encode(), 0)

    def release_lock(self, name: str, generation: int) -> None:
        if self._generation(name) != generation:
            raise StaleObject(f"{name} is no longer the lock we acquired; not deleting it")
        self._path(name).unlink(missing_ok=True)
        self._gen_path(name).unlink(missing_ok=True)


def open_store(local_root: Optional[str] = None):
    """The GCS store when OUTREACH_STATE_BUCKET is set, else a LocalStore."""
    return from_env() or LocalStore(local_root or os.environ.get("OUTREACH_STATE_DIR", "runs/state"))


class _NoSync:
    def pull(self) -> None: ...
    def push(self) -> None: ...


class DbSync:
    """Pulls the lead database from a remote store before a run and pushes it after each
    step, generation-checked so two executions cannot overwrite each other's marks."""

    def __init__(self, store, path, name: str = "outreach.db"):
        self.store, self.path, self.name, self.generation = store, path, name, 0

    def pull(self) -> None:
        self.generation = self.store.pull(self.name, self.path)

    def push(self) -> None:
        if Path(self.path).exists():
            self.generation = self.store.push(self.name, self.path, self.generation)


def make_db_sync(store, db_path):
    """No-op for a LocalStore (the database is already local), real sync for GCS."""
    return _NoSync() if isinstance(store, LocalStore) else DbSync(store, db_path)
