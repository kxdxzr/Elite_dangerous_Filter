"""Search a bundled, provenance-labelled technology-broker directory."""
import json
import math
import os
import sqlite3
from pathlib import Path

import filter_engine as eng

KINDS = ('Human', 'Guardian', 'Sirius', 'Rescue')


def path():
    return (os.environ.get('ELITE_FILTER_TECHNOLOGY_BROKERS_DB')
            or str(Path(__file__).resolve().parents[1] / 'assets' / 'technology_brokers' / 'default.sqlite3'))


def search(reference, radius=None):
    filename = path()
    if not os.path.isfile(filename):
        raise ValueError('Bundled technology broker directory is missing.')
    db = sqlite3.connect('file:' + Path(filename).resolve().as_posix() + '?mode=ro', uri=True)
    try:
        metadata = db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()
        rows = [(kind, json.loads(data)) for kind, data in db.execute('SELECT category, data FROM brokers')]
    finally:
        db.close()
    if not metadata:
        raise ValueError('Technology broker snapshot metadata is missing.')
    meta = json.loads(metadata[0])
    exact = [row for _, row in rows if str(row.get('system_name', '')).casefold() == reference.casefold()]
    if reference.casefold() == 'sol':
        canonical, coords, corrected = 'Sol', (0.0, 0.0, 0.0), False
    elif exact:
        canonical = exact[0]['system_name']
        coords = tuple(exact[0]['system_' + axis] for axis in 'xyz')
        corrected = False
    else:
        canonical, coords, corrected = eng.resolve_ref(reference)
    candidates = {}
    for kind, row in rows:
        if kind not in KINDS or (kind == 'Guardian'
                                 and str(row.get('type', '')).casefold() == 'dodec starport'):
            continue
        point = [row.get('system_' + axis) for axis in 'xyz']
        arrival = row.get('distance_to_arrival')
        if (not all(type(n) in (int, float) and math.isfinite(n) for n in point)
                or type(arrival) not in (int, float) or not math.isfinite(arrival) or arrival < 0):
            continue
        distance = eng.dist3(coords, point)
        band = 'near' if arrival <= 5000 else 'far'
        group = candidates.setdefault(kind, {})
        if band not in group or distance < group[band]['distance']:
            group[band] = dict(row, category=kind, distance=distance)
    result = []
    for kind in KINDS:
        near, far = candidates.get(kind, {}).get('near'), candidates.get(kind, {}).get('far')
        if near is None and far is None:
            continue
        selected = far if near is None or (far is not None and near['distance'] - far['distance'] > 100) else near
        if radius is None or selected['distance'] <= radius:
            result.append(selected)
    return dict(reference=canonical, corrected=bool(corrected), rows=result, metadata=meta)
