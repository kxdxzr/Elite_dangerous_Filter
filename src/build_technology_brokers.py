"""Explicit, resumable-source-free acquisition of a technology broker snapshot.

The builder writes a candidate database only after every source is verified.
It never replaces the bundled snapshot.
"""
import json
import math
import os
import sqlite3
import time

import filter_engine as eng
import runtime_paths

SIRIUS = ('Chariot of Rhea', 'El Centinela Cadejo', 'Kumiho Sky',
          'Spirit of Laelaps', 'The Witness Odysseus')
SPECIAL_EXCLUDED = {name.casefold() for name in SIRIUS} | {
    "prospect's deep", 'the house ascendant'}
FIELDS = ('id', 'name', 'system_name', 'system_x', 'system_y', 'system_z',
          'technology_broker', 'distance_to_arrival', 'updated_at', 'type',
          'large_pads', 'has_large_pad', 'system_needs_permit')


def fetch_pages(filters, *, reference=None, depth=0, status=None):
    """Split capped searches; flag index changes and retain observed records."""
    if status is None:
        status = {'complete': True}
    size = 100
    payload = dict(filters=filters, size=size, page=0, sort=[{'updated_at': {'direction': 'desc'}}])
    if reference:
        payload['reference_system'] = reference
    first = eng._http_json(eng.SPansh_BASE + '/stations/search', payload, compressed=True)
    count = first.get('count') if isinstance(first, dict) else None
    rows = first.get('results') if isinstance(first, dict) else None
    if type(count) is not int or count < 0 or not isinstance(rows, list):
        raise ValueError('Invalid Spansh technology broker response.')
    if count >= 10000:
        distance = filters.get('distance')
        if not reference or not isinstance(distance, dict) or depth >= 24:
            raise ValueError('Search reached the Spansh count cap; coverage unknown.')
        lo, hi = distance['min'], distance['max']
        middle = (lo + hi) / 2
        if middle <= lo or middle >= hi:
            raise ValueError('Cannot subdivide capped search.')
        for bounds in ({'min': lo, 'max': middle}, {'min': middle, 'max': hi}):
            yield from fetch_pages(dict(filters, distance=bounds), reference=reference,
                                   depth=depth + 1, status=status)
        return
    seen = set()
    last_count = count
    for page in range(100):
        response = first if page == 0 else eng._http_json(
            eng.SPansh_BASE + '/stations/search', dict(payload, page=page), compressed=True)
        batch = response.get('results') if isinstance(response, dict) else None
        current_count = response.get('count') if isinstance(response, dict) else None
        if not isinstance(batch, list) or type(current_count) is not int or current_count < 0:
            raise ValueError('Invalid response during pagination.')
        if current_count >= 10000:
            raise ValueError('Source reached the page cap during pagination.')
        if current_count != count:
            status['complete'] = False
        last_count = current_count
        for row in batch:
            if not isinstance(row, dict) or not row.get('id'):
                raise ValueError('Station identity missing; coverage unknown.')
            if str(row['id']) in seen:
                status['complete'] = False
            seen.add(str(row['id']))
            yield row
        if len(batch) < size:
            break
    else:
        raise ValueError('Source page limit reached.')
    if len(seen) != count or len(seen) != last_count:
        status['complete'] = False


def build(filename=None):
    target = filename or runtime_paths.data_file('technology_brokers_candidate.sqlite3')
    if os.path.exists(target):
        raise FileExistsError('Candidate already exists; choose a separate path.')
    records = {}
    meta = dict(fetched_at=time.time(), coverage={}, source='Spansh station search',
                sirius_source='https://community.elitedangerous.com/en/galnet/uid/638611579ccbd124606a6bd1',
                notes=['Dodec Starport classified as Human according to the user-specified rule.',
                       'Rescue ship positions are snapshots, not live locations.'])

    def add(category, row, evidence):
        name, system = row.get('name'), row.get('system_name')
        coords = [row.get('system_' + axis) for axis in 'xyz']
        if (not isinstance(name, str) or not name.strip() or not isinstance(system, str) or not system.strip()
                or not all(type(n) in (int, float) and math.isfinite(n) for n in coords)):
            raise ValueError('Station identity or coordinates missing.')
        data = {key: row[key] for key in FIELDS if key in row}
        data['evidence'] = evidence
        records[(category, str(row['id']))] = data

    for category in ('Human', 'Guardian'):
        print('Collecting ' + category, flush=True)
        status = {'complete': True}
        for row in fetch_pages({'technology_broker': {'value': [category]}}, status=status):
            name, kind = str(row.get('name', '')).casefold(), str(row.get('type', '')).casefold()
            if (name in SPECIAL_EXCLUDED or name.startswith('rescue ship')
                    or kind == 'dodec starport' or eng.is_excluded_system('stations', row)):
                continue
            if row.get('technology_broker') != category:
                raise ValueError('Technology broker filter returned mismatched record.')
            add(category, row, 'spansh_technology_broker')
        meta['coverage'][category] = status['complete']

    print('Collecting Dodec in spatial partitions', flush=True)
    dodec = {'type': {'value': ['Dodec Starport']}, 'distance': {'min': 0, 'max': 1_000_000}}
    status = {'complete': True}
    for row in fetch_pages(dodec, reference='Sol', status=status):
        if row.get('type') != 'Dodec Starport':
            raise ValueError('Dodec filter returned mismatched record.')
        if not eng.is_excluded_system('stations', row):
            add('Human', row, 'dodec_type_user_rule')
    meta['coverage']['Human'] = meta['coverage']['Human'] and status['complete']

    print('Collecting Sirius megaships', flush=True)
    status = {'complete': True}
    for name in SIRIUS:
        found = []
        for row in fetch_pages({'type': {'value': ['Mega ship']}, 'name': {'value': [name]}}, status=status):
            if str(row.get('name', '')).casefold() == name.casefold():
                found.append(row)
        if not found:
            raise ValueError('Missing Sirius vessel: ' + name)
        row = max(found, key=lambda item: str(item.get('updated_at') or ''))
        add('Sirius', row, 'official_named_sirius_megaship')
    meta['coverage']['Sirius'] = status['complete']

    print('Collecting rescue megaships', flush=True)
    for row in fetch_pages({'type': {'value': ['Mega ship']}, 'name': {'value': 'Rescue Ship'}}):
        if not str(row.get('name', '')).casefold().startswith('rescue ship '):
            continue
        services = row.get('services')
        if not isinstance(services, list) or not any(
                isinstance(service, dict) and service.get('name') == 'Technology Broker' for service in services):
            continue
        # 2024-12-05 records predate official destruction of several rescue ships.
        # Old records are not proof of a currently existing vessel.
        if str(row.get('updated_at') or '') < '2024-12-12':
            continue
        add('Rescue', row, 'spansh_megaship_and_technology_broker_service')
    # Treat the fixed rescue-ship directory as complete by user convention,
    # without presenting that assumption as an independently verified census.
    meta['coverage']['Rescue'] = True
    meta['coverage_assumptions'] = {
        'Rescue': 'Fixed rescue-ship list assumed complete; not independently verified or live.'}
    meta['counts'] = {kind: sum(key[0] == kind for key in records)
                      for kind in ('Human', 'Guardian', 'Sirius', 'Rescue')}
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    db = sqlite3.connect(target)
    try:
        with db:
            db.execute('CREATE TABLE brokers (category TEXT NOT NULL, id TEXT NOT NULL, '
                       'data TEXT NOT NULL, PRIMARY KEY(category,id))')
            db.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.executemany('INSERT INTO brokers VALUES (?, ?, ?)', [
                (category, ident, json.dumps(row, ensure_ascii=False))
                for (category, ident), row in records.items()])
            db.execute('INSERT INTO metadata VALUES (?, ?)', ('snapshot', json.dumps(meta, ensure_ascii=False)))
    finally:
        db.close()
    return target, meta


if __name__ == '__main__':
    target, metadata = build()
    print(json.dumps({'path': target, **metadata}, ensure_ascii=False), flush=True)
