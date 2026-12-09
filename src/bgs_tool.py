"""Single-system BGS snapshot from Spansh; no live CZ claims."""
from collections import Counter
from datetime import datetime, timezone
import math

import filter_engine as eng
import request_control


def _find_system(name, stop):
    """Find an exact name in Spansh's ranked name-search results."""
    request_control.RequestControl.check(stop)
    data = eng._http_json(
        eng.SPansh_BASE + '/systems/search',
        {'filters': {'name': {'value': name}}, 'size': 5, 'page': 0},
        compressed=True)
    request_control.RequestControl.check(stop)
    if not isinstance(data, dict) or not isinstance(data.get('results'), list):
        raise RuntimeError('Invalid Spansh system search response.')
    return next((row for row in data['results']
                 if isinstance(row, dict) and isinstance(row.get('name'), str)
                 and row['name'].strip().casefold() == name.casefold()), None)


def lookup(name, stop=None):
    """Resolve a system and return its faction snapshot and data coverage."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError('system must be a non-empty system name')
    requested = name.strip()
    with request_control.context(stop=stop):
        row = _find_system(requested, stop)
        if row is None:
            canonical, _, _ = eng.resolve_ref(requested)
            row = _find_system(canonical, stop)
            if row is None:
                raise RuntimeError('Resolved system was not found in Spansh search results.')
    canonical = row['name'].strip()
    corrected = requested.casefold() != canonical.casefold()
    controller = row.get('controlling_minor_faction')
    system = dict(
        name=canonical, requested=requested, corrected=corrected, id64=row.get('id64'),
        coords={key: row.get(key) for key in ('x', 'y', 'z')},
        allegiance=row.get('allegiance'), government=row.get('government'),
        security=row.get('security'), population=row.get('population'),
        primary_economy=row.get('primary_economy'), secondary_economy=row.get('secondary_economy'),
        region=row.get('region'), state=row.get('state'), controlling_faction=controller,
        controlling_faction_state=row.get('controlling_minor_faction_state'),
        updated_at=row.get('updated_at'))
    records = row.get('minor_faction_presences')
    valid = isinstance(records, list) and all(
        isinstance(item, dict) and isinstance(item.get('name'), str) and item['name'].strip()
        for item in records)
    factions = []
    states = Counter()
    active_states = Counter()
    at_war = 0
    if valid:
        for item in records:
            influence = item.get('influence')
            if (type(influence) not in (int, float) or not math.isfinite(influence)
                    or not 0 <= influence <= 1):
                influence = None
            lists = {}
            for key in ('active_states', 'pending_states', 'recovering_states'):
                value = item.get(key, [])
                if not isinstance(value, list) or any(not isinstance(s, str) for s in value):
                    valid = False
                    value = []
                lists[key] = value
            state = item.get('state')
            if isinstance(state, str) and state.strip():
                states[state] += 1
            is_controller = (isinstance(controller, str) and bool(controller.strip())
                             and item['name'].strip().casefold() == controller.strip().casefold())
            active = {s for s in lists['active_states'] if s.casefold() != 'none'}
            active_states.update(active)
            all_states = active | ({state} if isinstance(state, str) else set())
            at_war += bool({s.casefold() for s in all_states} & {'war', 'civil war'})
            factions.append(dict(
                name=item['name'], allegiance=item.get('allegiance'), government=item.get('government'),
                influence=influence, influence_percent=round(influence * 100, 4) if influence is not None else None,
                state=state, controlling=is_controller, **lists))
    factions.sort(key=lambda item: (item['influence'] is None, -(item['influence'] or 0), item['name'].casefold()))
    counts = (dict(total=len(factions), controlling=sum(f['controlling'] for f in factions),
                   at_war=at_war, by_state=dict(states), by_active_state=dict(active_states))
              if valid else None)
    return dict(system=system, factions=factions if isinstance(records, list) else None,
                faction_counts=counts, complete=valid,
                fetched_at=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'))
