"""Search a bundled, provenance-labelled technology-broker directory."""
import json
import os
import sqlite3
from pathlib import Path

from station_directory import nearest_by_kind, resolve_reference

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
    canonical, coords, corrected = resolve_reference(reference, (row for _, row in rows))
    entries = ((kind, dict(row, category=kind)) for kind, row in rows
               if not (kind == 'Guardian' and str(row.get('type', '')).casefold() == 'dodec starport'))
    result = nearest_by_kind(entries, KINDS, coords, radius)
    return dict(reference=canonical, corrected=bool(corrected), rows=result, metadata=meta)
