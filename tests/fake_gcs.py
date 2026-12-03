"""In-memory stand-in for a google.cloud.storage Bucket, with real generation semantics:
every write bumps the generation, and if_generation_match=0 means "must not exist"."""
from google.api_core.exceptions import PreconditionFailed


class FakeBucket:
    def __init__(self):
        self.objects = {}  # name -> (bytes, generation)
        self._generation = 0

    def _next(self):
        self._generation += 1
        return self._generation

    def blob(self, name):
        return FakeBlob(self, name)

    def list_blobs(self, prefix=""):
        blobs = []
        for name in sorted(self.objects):
            if name.startswith(prefix or ""):
                blob = FakeBlob(self, name)
                blob.generation = self.objects[name][1]
                blobs.append(blob)
        return blobs

    def get_blob(self, name):
        if name not in self.objects:
            return None
        blob = FakeBlob(self, name)
        blob.generation = self.objects[name][1]
        return blob


class FakeBlob:
    def __init__(self, bucket, name):
        self.bucket, self.name, self.generation = bucket, name, None

    def _check(self, if_generation_match):
        if if_generation_match is None:
            return
        current = self.bucket.objects.get(self.name, (None, 0))[1]
        if current != if_generation_match:
            raise PreconditionFailed(f"{self.name}: generation {current} != {if_generation_match}")

    def _write(self, data, if_generation_match):
        self._check(if_generation_match)
        self.generation = self.bucket._next()
        self.bucket.objects[self.name] = (data, self.generation)

    def upload_from_string(self, data, content_type=None, if_generation_match=None):
        self._write(data.encode() if isinstance(data, str) else data, if_generation_match)

    def upload_from_filename(self, filename, if_generation_match=None):
        with open(filename, "rb") as f:
            self._write(f.read(), if_generation_match)

    def download_as_bytes(self, if_generation_match=None):
        self._check(if_generation_match)
        return self.bucket.objects[self.name][0]

    def download_to_filename(self, filename, if_generation_match=None):
        data = self.download_as_bytes(if_generation_match)
        with open(filename, "wb") as f:
            f.write(data)

    def delete(self, if_generation_match=None):
        self._check(if_generation_match)
        self.bucket.objects.pop(self.name, None)
