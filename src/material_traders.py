"""Local, explicitly refreshed directory of Spansh material traders."""
import json
import math
import os
import sqlite3
import time
from pathlib import Path

import filter_engine as eng
from station_directory import nearest_by_kind, resolve_reference
from spansh_records import search_pages
import runtime_paths

KINDS = ('Raw', 'Manufactured', 'Encoded')
FIELDS = ('id', 'name', 'system_name', 'system_x', 'system_y', 'system_z',
          'material_trader', 'distance_to_arrival', 'updated_at', 'type',
          'large_pads', 'has_large_pad', 'system_needs_permit')


def path():
    return (os.environ.get('ELITE_FILTER_MATERIAL_TRADERS_DB')
            or str(Path(__file__).resolve().parents[1] / 'assets' / 'material_traders' / 'default.sqlite3'))


def refresh(stop=None):
    """Fetch all indexed kinds before replacing an existing local directory."""
    records = {}
    expected = {}
    started = time.time()
    for kind in KINDS:
        seen = set()
        filters = {'material_trader': {'value': [kind]}}
        for page, rows, count in search_pages('stations', filters, size=100, stop=stop,
                                              sort=[{'updated_at': {'direction': 'desc'}}]):
            if type(count) is not int or count < 0 or count >= 10000:
                raise ValueError('Material trader response or coverage is invalid; old directory retained.')
            if page == 0:
                expected[kind] = count
            elif count != expected[kind]:
                raise ValueError('Material trader count changed during refresh; old directory retained.')
            before = len(seen)
            for row in rows:
                if not isinstance(row, dict) or row.get('material_trader') != kind:
                    raise ValueError('Material trader record did not match its requested category.')
                name, system = row.get('name'), row.get('system_name')
                coords = [row.get('system_' + axis) for axis in 'xyz']
                if (not isinstance(name, str) or not name.strip()
                        or not isinstance(system, str) or not system.strip()
                        or not all(type(x) in (int, float) and math.isfinite(x) for x in coords)):
                    raise ValueError('Material trader record lacks identity or coordinates; old directory retained.')
                key = (system.casefold(), name.casefold(), kind)
                seen.add(key)
                if eng.is_excluded_system('stations', row):
                    continue
                records[key] = {key: row[key] for key in FIELDS if key in row}
            if rows and len(seen) == before:
                raise ValueError('Material trader page repeated; old directory retained.')
        if len(seen) != expected[kind]:
            raise ValueError('Material trader pages are incomplete or duplicate; old directory retained.')
    if stop is not None and stop.is_set():
        raise InterruptedError('Material trader refresh cancelled; old directory retained.')
    filename = os.environ.get('ELITE_FILTER_MATERIAL_TRADERS_DB') or runtime_paths.data_file('material_traders.sqlite3')
    os.makedirs(os.path.dirname(os.path.abspath(filename)), exist_ok=True)
    db = sqlite3.connect(filename, timeout=10)
    try:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS traders (identity TEXT PRIMARY KEY, data TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('DELETE FROM traders')
            db.executemany('INSERT INTO traders VALUES (?, ?)',
                           [(json.dumps(key, ensure_ascii=False), json.dumps(row, ensure_ascii=False))
                            for key, row in records.items()])
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?, ?)',
                       ('snapshot', json.dumps(dict(fetched_at=started, expected=expected,
                                                    saved=len(records)), ensure_ascii=False)))
    finally:
        db.close()
    return dict(fetched_at=started, expected=expected, saved=len(records))


def search(reference, radius=200):
    filename = path()
    if not os.path.isfile(filename):
        raise ValueError('Bundled material trader directory is missing or incomplete.')
    db = sqlite3.connect('file:' + os.path.abspath(filename).replace('\\', '/') + '?mode=ro', uri=True)
    try:
        metadata = db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()
        rows = [json.loads(row[0]) for row in db.execute('SELECT data FROM traders')]
    finally:
        db.close()
    if not metadata:
        raise ValueError('Material trader directory metadata missing.')
    meta = json.loads(metadata[0])
    canonical, coords, corrected = resolve_reference(reference, rows)
    entries = ((row['material_trader'], row) for row in rows)
    result = nearest_by_kind(entries, KINDS, coords, radius)
    return dict(reference=canonical, corrected=bool(corrected), rows=result, metadata=meta)
