"""Small concurrent-safe index of recently verified HGE candidates."""
import json
import math
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

import runtime_paths


def _path():
    directory = os.environ.get('ELITE_FILTER_HGE_CACHE_DIR')
    if directory:
        directory = os.path.abspath(os.path.expanduser(directory))
    else:
        directory = runtime_paths.cache_directory()
    return os.path.join(directory, 'hge_candidates_v1.sqlite3')


@contextmanager
def _connect():
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=2)
    db.execute('CREATE TABLE IF NOT EXISTS candidates ('
               'id64 TEXT NOT NULL, material TEXT NOT NULL, updated REAL NOT NULL, '
               'data TEXT NOT NULL, PRIMARY KEY(id64, material))')
    try:
        with db:
            yield db
    finally:
        db.close()


def load(material, now):
    """Read recent records using the source timestamp without deleting history."""
    cutoff = now.timestamp() - 86400
    with _connect() as db:
        if material == 'all':
            rows = db.execute('SELECT DISTINCT data FROM candidates WHERE updated >= ? AND updated <= ?',
                              (cutoff, now.timestamp())).fetchall()
        else:
            rows = db.execute('SELECT data FROM candidates WHERE material = ? AND updated >= ? AND updated <= ?',
                              (material, cutoff, now.timestamp())).fetchall()
    result = []
    for (value,) in rows:
        try:
            row = json.loads(value)
            if isinstance(row, dict):
                result.append(row)
        except (TypeError, ValueError):
            continue
    return result


def save(rows, now, rules, candidate, criteria):
    """Only persist identities that independently match each material rule."""
    with _connect() as db:
        for row in rows:
            ident = row.get('id64')
            pop = row.get('population')
            coords = [row.get(k) for k in ('x', 'y', 'z')]
            if (type(ident) is not int or ident < 0 or type(pop) not in (int, float)
                    or not math.isfinite(pop) or pop <= 0
                    or not all(type(v) in (int, float) and math.isfinite(v) for v in coords)):
                continue
            try:
                stamp = datetime.fromisoformat(row['updated_at'].replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                updated = stamp.timestamp()
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if not 0 <= now.timestamp() - updated <= 86400:
                continue
            # Keep only the fields needed to choose an online revalidation.
            item = {k: row.get(k) for k in ('id64', 'name', 'x', 'y', 'z', 'population', 'updated_at')}
            for material in rules:
                if candidate(row, criteria(material), now):
                    db.execute('INSERT OR REPLACE INTO candidates VALUES (?, ?, ?, ?)',
                               (str(ident), material, updated, json.dumps(item, ensure_ascii=False)))


def remove(ident, material):
    with _connect() as db:
        if material == 'all':
            db.execute('DELETE FROM candidates WHERE id64 = ?', (str(ident),))
        else:
            db.execute('DELETE FROM candidates WHERE id64 = ? AND material = ?', (str(ident), material))
