"""Shared TTL cache for public records. No stale-on-error fallback or failed entries."""
import hashlib
import threading
import time
import math
from collections import OrderedDict

from runtime_paths import data_file
import session_store

_memory = OrderedDict()
_locks = [threading.Lock() for _ in range(32)]
_guard = threading.Lock()


def _path(key):
    return data_file('pve_cache_' + hashlib.sha256(key.encode()).hexdigest()[:24] + '.json')


def _read(key, ttl):
    with _guard:
        record = _memory.get(key)
    if record is None:
        record = session_store.load(_path(key))
    stamp = record.get('fetched_at') if isinstance(record, dict) else None
    age = time.time() - stamp if type(stamp) in (int, float) and math.isfinite(stamp) else ttl + 1
    if isinstance(record, dict) and record.get('version') == 1 and 0 <= age < ttl and 'value' in record:
        _remember(key, record)
        return record['value'], dict(hit=True, fetched_at=stamp, age_seconds=age)
    return None


def peek(key, ttl):
    """Read a fresh successful entry without invoking a loader."""
    hit = _read(key, ttl)
    return (True, hit[0]) if hit is not None else (False, None)


def put(key, value, fetched_at=None):
    """Publish only fully verified successful responses; persistence is best effort."""
    record = dict(version=1, fetched_at=time.time() if fetched_at is None else fetched_at, value=value)
    try:
        session_store.save(_path(key), record)
    except OSError:
        pass
    _remember(key, record)


def cached(key, loader, ttl, force=False):
    lock = _locks[hash(key) % len(_locks)]
    with lock:
        hit = None if force else _read(key, ttl)
        if hit is not None:
            return hit
        value = loader()
        stamp = time.time()
        put(key, value, fetched_at=stamp)
        return value, dict(hit=False, fetched_at=stamp, age_seconds=0)


def clear_memory():
    with _guard:
        _memory.clear()


def _remember(key, record):
    with _guard:
        _memory[key] = record
        _memory.move_to_end(key)
        while len(_memory) > 256:
            _memory.popitem(last=False)
