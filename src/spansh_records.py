"""Exact system lookup and complete, grouped Spansh detail records."""
from copy import deepcopy

import filter_engine as eng
import pve_cache
from request_control import RequestControl, context


def exact_system(name, *, size, stop=None):
    """A ranked name search is not proof that the first row is the requested system."""
    RequestControl.check(stop)
    data = eng._http_json(eng.SPansh_BASE + '/systems/search',
                          {'filters': {'name': {'value': name}}, 'size': size, 'page': 0},
                          compressed=True)
    RequestControl.check(stop)
    rows = data.get('results') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError('Invalid Spansh system search response.')
    key = name.strip().casefold()
    return next((row for row in rows if isinstance(row, dict) and isinstance(row.get('name'), str)
                 and row['name'].strip().casefold() == key), None)


def search_pages(kind, filters, *, stop=None, size=500, max_pages=100, timeout=None, sort=None):
    """Exhaustive readers only: consumers validate identities and count semantics."""
    options = {} if timeout is None else {'timeout': timeout}
    for page in range(max_pages):
        RequestControl.check(stop)
        payload = dict(filters=filters, size=size, page=page)
        if sort is not None:
            payload['sort'] = sort
        with context(stop):
            data = eng._http_json(f'{eng.SPansh_BASE}/{kind}/search', payload, compressed=True, **options)
        RequestControl.check(stop)
        rows = data.get('results') if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > size:
            raise ValueError(f'Invalid {kind} response; coverage unknown.')
        yield page, rows, data.get('count')
        if len(rows) < size:
            return
    raise ValueError(f'{kind} page limit reached; coverage incomplete.')


def _fetch_grouped(kind, names, stop, timeout):
    """Only a short page closes a batch. A capped count cannot prove exhaustion."""
    grouped = {name.casefold(): [] for name in names}
    seen = set()
    expected = 0
    filters = {'system_name': {'value': names}}
    for _, rows, count in search_pages(kind, filters, stop=stop, timeout=timeout):
        if type(count) in (int, float) and 0 <= count < 10000:
            expected = max(expected, count)
        before = len(seen)
        for row in rows:
            if not isinstance(row, dict) or not all(isinstance(row.get(field), str) and row[field].strip()
                                                    for field in ('system_name', 'name')):
                raise ValueError(f'Missing {kind} identity; coverage unknown.')
            key = row['system_name'].casefold()
            if key not in grouped:
                raise ValueError(f'Unexpected system in {kind} response.')
            ident = row.get('id64' if kind == 'bodies' else 'id')
            identity = (key, 'name', row['name']) if ident is None else (key, 'id', str(ident))
            if identity not in seen:
                seen.add(identity)
                grouped[key].append(row)
        if rows and len(seen) == before:
            raise ValueError(f'{kind} pages repeated; coverage incomplete.')
    if expected > len(seen):
        raise ValueError(f'{kind} count exceeds returned coverage.')
    return grouped


def detail_batch(kind, names, refresh=False, stop=None, *, timeout=None, metadata=None):
    if kind not in ('stations', 'bodies'):
        raise ValueError('Unsupported detail kind')
    key = f'colonisation-{kind}-v1:' + '\n'.join(sorted(name.casefold() for name in names))
    RequestControl.check(stop)
    records, info = pve_cache.cached(key, lambda: _fetch_grouped(kind, names, stop, timeout),
                                     300, refresh)
    RequestControl.check(stop)
    if metadata is not None:
        metadata.update(info)
    return records


def load_bodies(names, refresh=False, stop=None, *, timeout=None):
    """Reuse only complete body records; preserve their timestamp when regrouping."""
    result, missing = {}, []
    for key, name in {n.casefold(): n for n in names}.items():
        RequestControl.check(stop)
        hit, records = pve_cache.peek('body-system-v1:' + key, 300) if not refresh else (False, None)
        if hit and isinstance(records, list):
            result[key] = deepcopy(records)
        else:
            missing.append(name)
    if not missing:
        return result
    metadata = {}
    loaded = detail_batch('bodies', missing, refresh, stop, metadata=metadata, timeout=timeout)
    RequestControl.check(stop)
    if any(not isinstance(loaded.get(name.casefold()), list) for name in missing):
        raise ValueError('Missing system body coverage.')
    for name in missing:
        key = name.casefold()
        pve_cache.put('body-system-v1:' + key, loaded[key], fetched_at=metadata.get('fetched_at'))
        result[key] = deepcopy(loaded[key])
    return result
