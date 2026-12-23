"""A single owned frame set per preview surface, with a retained-byte ceiling."""
from pathlib import Path
from tempfile import TemporaryDirectory

PREVIEW_CACHE_BYTES = 128 * 1024 * 1024


def check_frame_bytes(paths, limit=PREVIEW_CACHE_BYTES):
    if sum(Path(path).stat().st_size for path in paths if path) > limit:
        raise ValueError("Preview frames exceed the 128 MiB cache limit")


class PreviewCache:
    def __init__(self, root):
        self.root = Path(root)
        self._entry = None

    def begin(self):
        self.close()
        self._entry = TemporaryDirectory(prefix="frames_", dir=self.root)
        return self._entry.name

    def close(self):
        if self._entry is not None:
            self._entry.cleanup()
            self._entry = None
