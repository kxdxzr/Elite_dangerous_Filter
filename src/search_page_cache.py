"""Short-lived reuse of compressed CLI candidate pages, separate from inventory snapshots."""
from contextvars import ContextVar
from hashlib import sha256
import gzip
import json
from pathlib import Path
import struct
import time
import zlib

from file_io import atomic_write
from runtime_paths import cache_directory


current = ContextVar('candidate_pages', default=None)
_HEADER = struct.Struct('!32sd')
_MAX_BYTES = 12 * 1024 * 1024
_SLOTS = 16


class CandidatePages:
    """One CLI invocation. A changed first page invalidates the rest of that sequence."""
    def __init__(self, ttl):
        self.ttl = ttl
        self.hits = 0
        self.oldest = 0
        self.previous = None

    def key(self, url, data, page):
        # Preserve array and object ordering, including sort priorities.
        prefix = self.previous if page else b''
        # A miss that cannot be stored (e.g. plain JSON) must break the chain.
        self.previous = None
        if prefix is None or page >= _SLOTS:
            return None
        digest = sha256(prefix + url.encode() + b'\0' + data).digest()
        if not page:
            self.first_slot = digest[0] % _SLOTS
        # Consecutive pages must not evict an earlier link in their own chain.
        self.slot = (self.first_slot + page) % _SLOTS
        return digest

    def _path(self):
        # Direct-mapped slots bound disk usage without scanning or deleting other caches.
        return Path(cache_directory()) / 'cli_search_pages_v1' / f'{self.slot:02d}.gzpage'

    def read(self, key):
        if key is None:
            return None
        try:
            with self._path().open('rb') as stream:
                saved, stamp = _HEADER.unpack(stream.read(_HEADER.size))
                age = time.time() - stamp
                if saved != key or not 0 <= age < self.ttl:
                    return None
                body = stream.read(_MAX_BYTES + 1)
            if len(body) > _MAX_BYTES:
                return None
            result = json.loads(gzip.decompress(body).decode('utf-8-sig'))
            if not isinstance(result, dict) or not isinstance(result.get('results'), list):
                return None
        except (OSError, EOFError, ValueError, struct.error, zlib.error):
            return None
        self.previous = _HEADER.pack(key, stamp)
        self.hits += 1
        self.oldest = max(self.oldest, age)
        return result

    def store(self, key, body, result):
        if (key is None or len(body) > _MAX_BYTES or not isinstance(result, dict) or result.get('error')
                or not isinstance(result.get('results'), list)
                or not all(isinstance(row, dict) for row in result['results'])):
            return
        header = _HEADER.pack(key, time.time())
        try:
            atomic_write(self._path(), header + body)
            self.previous = header
        except OSError:
            pass  # A failed cache write must not discard a valid response.
