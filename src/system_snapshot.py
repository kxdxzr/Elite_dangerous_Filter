"""Shared, non-expiring Spansh system observations."""
import json
import time

import hge_cache


def save(rows, source, fetched_at=None):
    stamp = time.time() if fetched_at is None else fetched_at
    records = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name'].strip():
            continue
        factions = row.get('minor_faction_presences')
        if not isinstance(factions, list) or not all(
                isinstance(f, dict) and all(isinstance(f.get(k), str) and f[k].strip()
                                            for k in ('name', 'government', 'allegiance'))
                for f in factions):
            continue
        fields = ('id64', 'name', 'x', 'y', 'z', 'population', 'updated_at',
                  'controlling_minor_faction', 'controlling_power', 'minor_faction_presences')
        data = {key: row[key] for key in fields if key in row}
        records.append((row['name'].strip().casefold(), row['name'], stamp, source,
                        row.get('updated_at'), json.dumps(data, ensure_ascii=False)))
    if not records:
        return
    with hge_cache._connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS system_snapshots ('
                   'name_key TEXT PRIMARY KEY, name TEXT NOT NULL, fetched_at REAL NOT NULL, '
                   'source TEXT NOT NULL, source_updated_at TEXT, data TEXT NOT NULL)')
        db.executemany(
            'INSERT INTO system_snapshots VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(name_key) DO UPDATE SET name=excluded.name, fetched_at=excluded.fetched_at, '
            'source=excluded.source, source_updated_at=excluded.source_updated_at, data=excluded.data '
            'WHERE excluded.fetched_at >= system_snapshots.fetched_at', records)


def load(name, max_age, now=None):
    stamp = time.time() if now is None else now
    with hge_cache._connect() as db:
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_snapshots'").fetchone()
        if not exists:
            return None
        record = db.execute('SELECT fetched_at, data FROM system_snapshots WHERE name_key = ?',
                            (name.strip().casefold(),)).fetchone()
    if not record or not 0 <= stamp - record[0] < max_age:
        return None
    try:
        value = json.loads(record[1])
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) and str(value.get('name', '')).strip().casefold() == name.strip().casefold() else None
