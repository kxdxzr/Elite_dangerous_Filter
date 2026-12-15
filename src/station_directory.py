"""Shared spatial selection for offline station directories."""
import math

import filter_engine as eng


def _point(row):
    coords = tuple(row.get('system_' + axis) for axis in 'xyz')
    if all(type(value) in (int, float) and math.isfinite(value) for value in coords):
        return coords
    return None


def resolve_reference(reference, rows):
    key = reference.strip().casefold()
    if key == 'sol':
        return 'Sol', (0.0, 0.0, 0.0), False
    for row in rows:
        if str(row.get('system_name', '')).strip().casefold() == key:
            point = _point(row)
            if point is not None:
                return row['system_name'], point, False
    return eng.resolve_ref(reference)


def nearest_by_kind(entries, kinds, coords, radius):
    """Choose within each arrival band first, then apply preference and radius."""
    candidates = {}
    for kind, row in entries:
        point = _point(row)
        arrival = row.get('distance_to_arrival')
        if (kind not in kinds or point is None or type(arrival) not in (int, float)
                or not math.isfinite(arrival) or arrival < 0):
            continue
        distance = eng.dist3(coords, point)
        band = 'near' if arrival <= 5000 else 'far'
        pair = candidates.setdefault(kind, {})
        if band not in pair or distance < pair[band]['distance']:
            pair[band] = dict(row, distance=distance)
    result = []
    for kind in kinds:
        pair = candidates.get(kind)
        if not pair:
            continue
        near, far = pair.get('near'), pair.get('far')
        selected = far if near is None or (far and near['distance'] - far['distance'] > 100) else near
        if radius is None or selected['distance'] <= radius:
            result.append(selected)
    return result
