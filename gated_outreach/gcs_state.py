"""Generation-checked GCS objects: the optional shared state for a cloud job.

Every read remembers the object's generation; every write says "only if it is still that
generation". Two executions that pulled the same database can therefore never silently
overwrite each other's work: the second writer gets StaleObject and exits non-zero.
Generation 0 means "the object must not exist yet".

`LocalStore` (store.py) has the same interface for running on one machine.
"""
import json
import os
from pathlib import Path
from typing import List, Optional, Tuple


class StaleObject(RuntimeError):
    """The object changed since we read it; refusing to overwrite."""


class LockHeld(RuntimeError):
    """Another execution holds this lock."""


def _precondition_failed():
    from google.api_core.exceptions import PreconditionFailed
    return PreconditionFailed


class GcsState:
    def __init__(self, bucket):
        self.bucket = bucket

    def pull(self, name: str, dest: Path) -> int:
        blob = self.bucket.get_blob(name)
        if blob is None:
            return 0
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        try:
            blob.download_to_filename(str(dest), if_generation_match=blob.generation)
        except _precondition_failed() as e:
            raise StaleObject(f"{name} changed while reading it (expected generation {blob.generation})") from e
        return blob.generation

    def push(self, name: str, src: Path, generation: int) -> int:
        blob = self.bucket.blob(name)
        try:
            blob.upload_from_filename(str(src), if_generation_match=generation)
        except _precondition_failed() as e:
            raise StaleObject(f"{name} changed since generation {generation}; refusing to overwrite") from e
        return blob.generation

    def read_json(self, name: str) -> Tuple[Optional[dict], int]:
        blob = self.bucket.get_blob(name)
        if blob is None:
            return None, 0
        try:
            data = json.loads(blob.download_as_bytes(if_generation_match=blob.generation))
        except _precondition_failed() as e:
            raise StaleObject(f"{name} changed while reading it (expected generation {blob.generation})") from e
        return data, blob.generation

    def write_json(self, name: str, data: dict, generation: int) -> int:
        blob = self.bucket.blob(name)
        try:
            blob.upload_from_string(json.dumps(data, indent=2, sort_keys=True),
                                    content_type="application/json", if_generation_match=generation)
        except _precondition_failed() as e:
            raise StaleObject(f"{name} changed since generation {generation}; refusing to overwrite") from e
        return blob.generation

    def list_names(self, prefix: str) -> List[str]:
        return [blob.name for blob in self.bucket.list_blobs(prefix=prefix)]

    def acquire_lock(self, name: str, owner: str) -> int:
        blob = self.bucket.blob(name)
        try:
            blob.upload_from_string(owner, if_generation_match=0)
        except _precondition_failed() as e:
            raise LockHeld(f"{name} is held by {self._owner(name)}. If that execution is dead, "
                           f"delete the object and retry.") from e
        return blob.generation

    def release_lock(self, name: str, generation: int) -> None:
        try:
            self.bucket.blob(name).delete(if_generation_match=generation)
        except _precondition_failed() as e:
            raise StaleObject(f"{name} is no longer the lock we acquired (generation {generation}); "
                              f"not deleting it") from e

    def _owner(self, name: str) -> str:
        try:
            return self.bucket.get_blob(name).download_as_bytes().decode()
        except Exception:
            return "an unknown owner"


def from_env() -> Optional[GcsState]:
    """A GcsState for the bucket named in OUTREACH_STATE_BUCKET, or None when unset."""
    bucket = os.getenv("OUTREACH_STATE_BUCKET", "").strip()
    if not bucket:
        return None
    from google.cloud import storage
    return GcsState(storage.Client().bucket(bucket))
