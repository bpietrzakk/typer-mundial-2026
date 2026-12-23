# crest image proxy: football-data crests downloaded once, then served by us
# two levels: in-memory LRU + files on disk (CREST_CACHE_DIR, default /tmp)
# so the browser never asks crests.football-data.org for 40 images at once
# both levels are bounded, the disk one by size and by number of entries
# (the oldest go first)

import logging
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

import httpx

from domain.crests import canonical_crest_url, crest_cache_key

logger = logging.getLogger(__name__)

MAX_MEMORY_ITEMS = 500
MAX_IMAGE_BYTES = 2 * 1024 * 1024
# far more than all crests and logos need together
MAX_DISK_BYTES = 50 * 1024 * 1024
MAX_DISK_ENTRIES = 2000
# the files this cache writes, nothing else in the folder is counted or removed
_OWN_FILE = re.compile(r"([0-9a-f]{64})(?:\.img|\.type|(?:\.\w+)?\.part)")
# a temporary file this old was left by a stopped process, nobody is writing it
STALE_PART_SECONDS = 60
TIMEOUT_SECONDS = 5.0


class CrestNotAllowed(ValueError):
    """URL is not a football-data crest."""


class CrestUpstreamError(Exception):
    """football-data did not give us an image."""


def default_cache_dir() -> Path:
    return Path(os.getenv("CREST_CACHE_DIR") or Path(tempfile.gettempdir()) / "czutka-crests")


class CrestCache:
    def __init__(
        self,
        cache_dir: Path,
        max_items: int = MAX_MEMORY_ITEMS,
        timeout: float = TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
        max_disk_bytes: int = MAX_DISK_BYTES,
        max_disk_entries: int = MAX_DISK_ENTRIES,
    ):
        self._dir = Path(cache_dir)
        self._max_items = max_items
        self._max_disk_bytes = max_disk_bytes
        self._max_disk_entries = max_disk_entries
        self._timeout = timeout
        self._transport = transport  # tests pass httpx.MockTransport
        self._memory: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._lock = threading.Lock()
        # what is on disk, oldest first: key -> bytes. kept up to date on every
        # write, the folder itself is read only once per process
        self._entries: OrderedDict[str, int] = OrderedDict()
        self._disk_bytes = 0
        self._entries_lock = threading.Lock()  # never held while touching files
        self._tidy_lock = threading.Lock()  # one thread tidies, nobody waits for it
        self._scanned = False
        self.upstream_calls = 0

    def get(self, url: str) -> tuple[bytes, str]:
        """Return (image bytes, content type) for a crest url."""
        canonical = canonical_crest_url(url)
        if canonical is None:
            raise CrestNotAllowed(url)
        key = crest_cache_key(canonical)

        with self._lock:
            hit = self._memory.get(key)
            if hit is not None:
                self._memory.move_to_end(key)
                return hit

        image = self._read_disk(key)
        if image is None:
            image = self._download(canonical)
            size = self._write_disk(key, image)
            if size:
                self._count(key, size)
                self._tidy()
        self._remember(key, image)
        return image

    def _remember(self, key: str, image: tuple[bytes, str]) -> None:
        with self._lock:
            self._memory[key] = image
            self._memory.move_to_end(key)
            # drop the least recently used ones
            while len(self._memory) > self._max_items:
                self._memory.popitem(last=False)

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self._dir / f"{key}.img", self._dir / f"{key}.type"

    def _read_disk(self, key: str) -> tuple[bytes, str] | None:
        data_path, type_path = self._paths(key)
        try:
            data, content_type = data_path.read_bytes(), type_path.read_text().strip()
        except (OSError, ValueError):
            return None
        # a broken entry is a miss, not an answer
        if not data or not content_type.startswith("image/"):
            return None
        return data, content_type

    def _write_disk(self, key: str, image: tuple[bytes, str]) -> int:
        # disk is only a bonus, a full or read-only disk must not break the image.
        # returns the bytes the entry takes, 0 when it was not written
        data_path, type_path = self._paths(key)
        content_type = image[1].encode()
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            # type first, the data file is what marks a complete entry
            self._write_file(type_path, content_type)
            self._write_file(data_path, image[0])
        except OSError:
            logger.warning("crest cache: could not write %s", data_path, exc_info=True)
            self._drop_lone_type(data_path, type_path)
            return 0
        return len(image[0]) + len(content_type)

    def _drop_lone_type(self, data_path: Path, type_path: Path) -> None:
        # a type file without its image is not an entry and would not be counted
        try:
            if not data_path.exists():
                type_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("crest cache: could not remove %s", type_path, exc_info=True)

    def _write_file(self, path: Path, content: bytes) -> None:
        # written next to the target and renamed, so readers see all of it or nothing.
        # every writer has its own temporary file
        handle, temporary = tempfile.mkstemp(dir=self._dir, prefix=f"{path.stem}.", suffix=".part")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(content)
            os.replace(temporary, path)
        except OSError:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _count(self, key: str, size: int) -> None:
        with self._entries_lock:
            self._disk_bytes += size - self._entries.pop(key, 0)
            self._entries[key] = size

    def _over_limit(self) -> bool:
        with self._entries_lock:
            # the newest entry stays even when it alone is over the limit
            return len(self._entries) > 1 and (
                self._disk_bytes > self._max_disk_bytes or len(self._entries) > self._max_disk_entries
            )

    def _tidy(self) -> None:
        # whoever finds another thread tidying just goes on with its request,
        # the busy one looks again before it stops
        while self._tidy_lock.acquire(blocking=False):
            try:
                if not self._scanned:
                    self._scan()
                self._trim()
            finally:
                self._tidy_lock.release()
            if not self._over_limit():
                return

    def _scan(self) -> None:
        # count what an earlier process left in the folder
        found: dict[str, tuple[float, int]] = {}  # key -> newest mtime, bytes
        try:
            with os.scandir(self._dir) as listing:
                for item in listing:
                    own = _OWN_FILE.fullmatch(item.name)
                    if own is None:
                        continue
                    try:
                        stat = item.stat()
                        if item.name.endswith(".part"):
                            if time.time() - stat.st_mtime > STALE_PART_SECONDS:
                                os.unlink(item.path)
                            continue
                    except OSError:
                        continue  # gone in the meantime
                    mtime, size = found.get(own[1], (0.0, 0))
                    found[own[1]] = (max(mtime, stat.st_mtime), size + stat.st_size)
        except OSError:
            logger.warning("crest cache: could not read %s", self._dir, exc_info=True)
            return
        oldest_first = sorted(found.items(), key=lambda item: item[1][0])
        entries = OrderedDict((key, size) for key, (_, size) in oldest_first)
        with self._entries_lock:
            # written while we were reading: these are the newest
            for key, size in self._entries.items():
                entries.pop(key, None)
                entries[key] = size
            self._entries = entries
            self._disk_bytes = sum(entries.values())
        self._scanned = True

    def _trim(self) -> None:
        # over the limit: drop the oldest down to 90% of it, so the next writes
        # do not have to trim again. files are removed outside the entries lock
        if not self._over_limit():
            return
        dropped = []
        with self._entries_lock:
            while len(self._entries) > 1 and (
                self._disk_bytes > self._max_disk_bytes * 9 // 10
                or len(self._entries) > self._max_disk_entries * 9 // 10
            ):
                key, size = self._entries.popitem(last=False)
                self._disk_bytes -= size
                dropped.append(key)
        for key in dropped:
            for path in self._paths(key):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("crest cache: could not remove %s", path, exc_info=True)

    def _download(self, url: str) -> tuple[bytes, str]:
        self.upstream_calls += 1
        try:
            # no redirects on purpose, they could lead to another host
            with httpx.Client(timeout=self._timeout, transport=self._transport, follow_redirects=False) as client:
                resp = client.get(url)
        except httpx.HTTPError as exc:
            raise CrestUpstreamError(f"{url}: {exc}") from exc

        content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        if resp.status_code != 200:
            raise CrestUpstreamError(f"{url}: HTTP {resp.status_code}")
        if not content_type.startswith("image/"):
            raise CrestUpstreamError(f"{url}: not an image ({content_type or 'no type'})")
        if not resp.content or len(resp.content) > MAX_IMAGE_BYTES:
            raise CrestUpstreamError(f"{url}: bad size {len(resp.content)}")
        return resp.content, content_type


_default: CrestCache | None = None
_default_lock = threading.Lock()


def get_crest_cache() -> CrestCache:
    # one cache per process, created on first use
    global _default
    with _default_lock:
        if _default is None:
            _default = CrestCache(default_cache_dir())
        return _default
