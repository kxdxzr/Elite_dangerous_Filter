"""Local, explicitly refreshed directory of Spansh material traders."""
import json
import math
import os
import sqlite3
import time
from pathlib import Path

import filter_engine as eng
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
        for page in range(100):
            if stop is not None and stop.is_set():
                raise InterruptedError('Material trader refresh cancelled; old directory retained.')
            response = eng._http_json(eng.SPansh_BASE + '/stations/search',
                {'filters': {'material_trader': {'value': [kind]}}, 'size': 100, 'page': page,
                 'sort': [{'updated_at': {'direction': 'desc'}}]}, compressed=True)
            rows = response.get('results') if isinstance(response, dict) else None
            count = response.get('count') if isinstance(response, dict) else None
            if not isinstance(rows, list) or type(count) is not int or count < 0 or count >= 10000:
                raise ValueError('Material trader response or coverage is invalid; old directory retained.')
            if page == 0:
                expected[kind] = count
            elif count != expected[kind]:
                raise ValueError('Material trader count changed during refresh; old directory retained.')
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
            if len(rows) < 100:
                break
        else:
            raise ValueError('Material trader page limit reached; old directory retained.')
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
    exact = [row for row in rows if row['system_name'].casefold() == reference.casefold()]
    if reference.casefold() == 'sol':
        canonical, coords, corrected = 'Sol', (0.0, 0.0, 0.0), False
    elif exact:
        canonical = exact[0]['system_name']
        coords = tuple(exact[0]['system_' + axis] for axis in 'xyz')
        corrected = False
    else:
        canonical, coords, corrected = eng.resolve_ref(reference)
    candidates = {}
    for row in rows:
        distance = eng.dist3(coords, tuple(row['system_' + axis] for axis in 'xyz'))
        kind = row['material_trader']
        arrival = row.get('distance_to_arrival')
        if type(arrival) not in (int, float) or not math.isfinite(arrival) or arrival < 0:
            continue
        category = 'near' if arrival <= 5000 else 'far'
        pair = candidates.setdefault(kind, {})
        if category not in pair or distance < pair[category]['distance']:
            pair[category] = dict(row, distance=distance)
    result = {}
    for kind, pair in candidates.items():
        near, far = pair.get('near'), pair.get('far')
        if near is None and far is None:
            continue
        selected = far if near is None or (far is not None and near['distance'] - far['distance'] > 100) else near
        if selected['distance'] <= radius:
            result[kind] = selected
    return dict(reference=canonical, corrected=bool(corrected), rows=[result[k] for k in KINDS if k in result],
                metadata=meta)
