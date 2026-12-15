"""Operation adapters over the shared search engines."""
from copy import deepcopy
import dataclasses
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys

from agent_tools.protocol import DEFAULT_RETURN_ROWS, INTERFACE_VERSION, MAX_RETURN_ROWS, _clean, _rows
from agent_tools.registry import build_registry
from agent_tools.validation import _flag, _limit, _number
from system_filter_fields import COUNT_FIELDS
import app_metadata
import bgs_tool
import colonisation_tool
import engineer_destinations
import engineer_shopping
import filter_engine as eng
import full_outfitting
import hge_tool
import journal_location
import material_traders
import module_spec_pairs
import outfitting_snapshot
import powerplay_tool
import pve_tool
import rare_goods
import runtime_paths
import spansh_filter
import technology_brokers
import waypoint_route

SYSTEM_FIELDS = dict(spansh_filter.SYSTEM_FIELDS, **COUNT_FIELDS)

CONDITION_OPS = ('in', 'not in', '=', '!=', 'contains',
                 '<', '<=', '>', '>=', 'between', 'outside', 'true', 'false')

OUTFITTING_OPTIONS = ('other_discounts', 'neutral_ships', 'federal_ships',
                      'imperial_ships', 'guardian', 'special_equipment',
                      'require_discount', 'ax_weapons', 'universal_limpets')


def _stopped(args):
    return bool(args.get('stop') is not None and args['stop'].is_set())


def _options(args):
    group = args.get('group')
    groups = {
        'condition_operators': list(CONDITION_OPS),
        'system_fields': dict(sorted(SYSTEM_FIELDS.items())),
        'station_fields': dict(sorted(spansh_filter.STATION_FIELDS.items())),
        'colonisation_body_fields': dict(sorted(colonisation_tool.BODY_FIELDS.items())),
        'colonisation_ring_fields': dict(sorted(colonisation_tool.RING_FIELDS.items())),
        'colonisation_operators': list(colonisation_tool.OPERATORS),
        'colonisation_values': colonisation_tool.VALUES,
        'hge_materials': hge_tool.MATERIAL_LABELS,
        'hge_population_options': hge_tool.POPULATION_OPTIONS,
        'hge_freshness_options': hge_tool.FRESHNESS_OPTIONS,
        'powerplay_powers': list(powerplay_tool.POWERS),
        'rare_goods_sources': list(rare_goods.SOURCE_SYSTEMS),
        'engineer_destinations': list(engineer_destinations.CHOICES),
        'engineer_module_specs': {name: codes.split() for name, codes in module_spec_pairs.PAIR_CODES.items()},
        'modules_condition_keys': {
            'class': 'List of class digits as strings, e.g. ["5"]; combines AND-wise with the module name',
            'rating': 'List of rating letters as strings, e.g. ["A"]',
            'weapon_mode': 'Fixed | Gimballed | Turreted',
            'module_slot': 'Slot-group label as used by the GUI condition editor',
            'fresh_days': 'Positive int: the offer is in stock and its data is no older than N days',
            'discounted': 'true: match discounted offers only (discount rules, not personal discounts)',
        },
        'engineer_purchase_keys': {
            'name': 'Module or ship-weapon product name (required)',
            'class': 'Single class digit, e.g. 5 (optional)',
            'rating': 'Single rating letter, e.g. A (optional)',
            'weapon_mode': 'Fixed | Gimballed | Turreted (optional)',
            'discounted': 'true (default): only stations known to sell it discounted',
            'fresh_days': 'Positive int: offer data no older than N days (optional)',
        },
    }
    if group is None:
        return dict(groups=sorted(groups)), 'ok', dict(complete=True), {}
    if group not in groups:
        raise ValueError(f'Unknown options group {group!r}; available groups: ' + ', '.join(sorted(groups)))
    return dict(group=group, values=_clean(groups[group])), 'ok', dict(complete=True), {}


def _generic_search(kind, args):
    conditions = args.get('conditions')
    if not isinstance(conditions, list) or not conditions:
        raise ValueError('conditions must be a non-empty list of condition objects')
    normalized = eng.normalize_conditions(kind, deepcopy(conditions))
    want = _limit(args, 'want', DEFAULT_RETURN_ROWS, 1, 10000)
    max_pages = _limit(args, 'max_pages', 25, 1, 1000)
    page_size = _limit(args, 'page_size', 500, 1, 500)
    corrections, notes = [], eng.SearchNotes()
    rows, total, scanned = eng.search(kind, normalized, want=want, max_pages=max_pages,
                                      stop=args['stop'], corrections=corrections, notes=notes,
                                      page_size=page_size,
                                      http=lambda url, payload: eng._http_json(url, payload, compressed=True))
    results, truncated = _rows(rows, args['return_rows'], args['fields'])
    termination = notes.status
    if not termination.success and _stopped(args):
        termination = eng.Status.CANCELLED
    status = ('ok' if termination.success else 'cancelled' if termination == eng.Status.CANCELLED
              else 'partial')
    reason = {
        eng.Status.EXHAUSTED: 'Candidate pages exhausted.',
        eng.Status.TARGET: 'Requested result count reached; further matches may exist.',
        eng.Status.CONTRADICTION: 'Conditions cannot match.',
        eng.Status.CANCELLED: 'Stopped before candidates were exhausted; verified hits are retained.',
        eng.Status.DUPLICATE: 'Server repeated a candidate page; scan incomplete.',
        eng.Status.LIMIT: 'Page limit reached before exhausting candidates.',
    }.get(termination, 'Candidate scan incomplete.')
    coverage = dict(complete=status == 'ok', reason=reason, scanned=scanned,
                    termination=termination.value, pages_exhausted=termination == eng.Status.EXHAUSTED,
                    target_reached=len(rows) >= want, missing_fields=list(notes.missing_fields),
                    server_count=total, returned=len(results), truncated=truncated)
    payload = dict(kind=kind, conditions=_clean(normalized), results=results)
    extras = dict(notes=notes, corrections=corrections)
    return payload, status, coverage, extras


def _search_systems(args):
    return _generic_search('systems', args)


def _search_stations(args):
    return _generic_search('stations', args)


def _criteria_kwargs(criteria_class, args, skip=()):
    names = {field.name for field in dataclasses.fields(criteria_class)}
    return {key: args[key] for key in names if key in args and key not in skip}


def _pve(args):
    kwargs = _criteria_kwargs(pve_tool.Criteria, args)
    kwargs.setdefault('radius', 100)
    kwargs.setdefault('min_factions', 5)
    kwargs.setdefault('cnb_fallback', False)
    include_unknown = args.get('include_unknown', False)
    if type(include_unknown) is not bool:
        raise ValueError('include_unknown must be a boolean')
    criteria = pve_tool.Criteria(**kwargs).validate()
    info, rows = pve_tool.search(criteria, stop=args['stop'])
    unknown_excluded = 0
    if not include_unknown:
        retained = [row for row in rows if row.get('site_evidence') in
                    (('res', 'rings', 'cnb') if criteria.cnb_fallback else ('res', 'rings'))]
        unknown_excluded = sum(row.get('site_evidence') not in ('res', 'rings', 'cnb') for row in rows)
        rows = retained
        info['hits'] = len(rows)
        if unknown_excluded:
            info['complete'] = False
            info.setdefault('notes', []).append(
                f'{unknown_excluded} candidate(s) omitted because RES or ring evidence was not confirmed.')
    results, truncated = _rows(rows, args['return_rows'], args['fields'])
    stopped = _stopped(args)
    complete = bool(info.get('complete')) and not stopped
    status = 'ok' if complete else 'cancelled' if stopped else 'partial'
    coverage = dict(
        complete=complete,
        reason=('Complete dataset scan finished; site evidence distinguishes confirmed RES, ring-inferred sites and unknown records.'
                if complete else 'Stopped.' if status == 'cancelled' else
                'Dataset scan incomplete (errors, stop or page limits); an empty result does not prove absence.'),
        scanned=info.get('scanned', 0), mode=info.get('mode'),
        confirmed_res=info.get('confirmed_res', 0), inferred_res=info.get('inferred_res', 0),
        hits=info.get('hits'), detail_requests=info.get('detail_requests'), unknown_excluded=unknown_excluded,
        returned=len(results), truncated=truncated)
    payload = dict(criteria=_clean(vars(criteria)), results=results)
    extras = dict(notes=info.get('notes', []), errors=info.get('errors', []))
    return payload, status, coverage, extras


def _hge(args):
    raw = dict(args)
    for key, table in (('population', hge_tool.POPULATION_OPTIONS), ('freshness', hge_tool.FRESHNESS_OPTIONS)):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            match = next((label for label, bound in table.items() if bound == value), None)
            if match is None:
                raise ValueError(f'{key}: no option equals {value}; see options group hge_{key}_options')
            raw[key] = match
    kwargs = _criteria_kwargs(hge_tool.Criteria, raw)
    if 'radius' not in raw:
        kwargs['radius'] = hge_tool.DEFAULT_RADIUS
    if 'want' not in raw:
        kwargs['want'] = 5
    criteria = hge_tool.Criteria(**kwargs).validate()
    def trace(event, **details):
        log_call('hge_' + event, 'search_hge', details=details)

    def progress(_message, details=None):
        details = details or {}
        phase = details.get('phase')
        if phase in ('resolve', 'fetch', 'page'):
            log_call('hge_progress', 'search_hge', details={
                key: details.get(key) for key in ('phase', 'page', 'pages', 'scanned', 'hits', 'total')
                 if key in details})

    sent = 0
    def on_results(rows):
        nonlocal sent
        for row in rows:
            if sent >= args['return_rows']:
                return
            projected, _ = _rows([row], 1, args['fields'])
            args['candidate_callback'](projected[0])
            sent += 1

    streaming = {'on_results': on_results} if args.get('candidate_callback') else {}
    if 'radius' in raw:
        result = hge_tool.search(criteria, stop=args['stop'], fallback_radius=None,
                                 trace=trace, progress=progress, **streaming)
    else:
        result = hge_tool.search(criteria, stop=args['stop'], fallback_radius=hge_tool.FALLBACK_RADIUS,
                                 fallback_from_radius=hge_tool.DEFAULT_RADIUS, trace=trace, progress=progress, **streaming)
    results, truncated = _rows(result['rows'], args['return_rows'], args['fields'])
    stopped = bool(result.get('stopped')) or _stopped(args)
    failed = bool(result.get('paused') or result.get('error'))
    termination = (eng.Status.CANCELLED if stopped else eng.Status.PAUSED if result.get('paused')
                   else result.get('termination', eng.Status.UNKNOWN))
    complete = not stopped and not failed and termination.success
    status = 'cancelled' if stopped and not complete else 'ok' if complete else 'partial'
    coverage = dict(
        complete=complete,
        termination=termination.value,
        reason=('Requested count reached or candidate scan exhausted; faction states are not live signal spawns.'
                if complete else 'Stopped.' if status == 'cancelled' else
                'Network interruption or page limit; verified rows retained; rerun for a fresh scan.'),
        scanned=result['scanned'], server_count=result['total'],
        fetched_at=result.get('fetched_at'), returned=len(results), truncated=truncated)
    applied = result.get('criteria', criteria)
    payload = dict(criteria=_clean(vars(applied)), results=results)
    extras = dict(notes=result['notes'], errors=[result['error']] if result.get('error') else [],
                  fallback=result.get('fallback'))
    return payload, status, coverage, extras


def _purchase_condition(entry):
    if not isinstance(entry, dict) or not str(entry.get('name', '')).strip():
        raise ValueError('Each purchase needs a non-empty module/weapon name')
    condition = dict(type='field', field='modules', op='=', text=str(entry['name']).strip(),
                     discounted=bool(entry.get('discounted', True)))
    if entry.get('class') is not None:
        condition['class'] = [str(entry['class'])]
    if entry.get('rating') is not None:
        condition['rating'] = [str(entry['rating']).strip()]
    if entry.get('weapon_mode'):
        condition['weapon_mode'] = str(entry['weapon_mode'])
    if entry.get('fresh_days') is not None:
        condition['fresh_days'] = _limit(entry, 'fresh_days', 1, 1, 3650)
    return condition


def _engineer_shopping(args):
    purchases = args.get('purchases')
    if not isinstance(purchases, list) or not purchases:
        raise ValueError('purchases must be a non-empty list of {name, class?, rating?, weapon_mode?, discounted?, fresh_days?}')
    module_conditions = [_purchase_condition(entry) for entry in purchases]
    max_extra_jumps = args.get('max_extra_jumps', 1)
    if isinstance(max_extra_jumps, bool) or not isinstance(max_extra_jumps, int) or max_extra_jumps < 0:
        raise ValueError('max_extra_jumps must be a non-negative integer')
    for key in ('ignore_carriers', 'ignore_planetary'):
        if key in args and not isinstance(args[key], bool):
            raise ValueError(f'{key} must be a boolean')
    if 'arrival_ls' in args and args['arrival_ls'] is not None:
        _number(args['arrival_ls'], 'arrival_ls')
    criteria = engineer_shopping.build_criteria(
        args.get('origin', ''), args.get('destination', ''), args.get('jump_range'),
        args.get('arrival_ls'), module_conditions,
        ignore_carriers=bool(args.get('ignore_carriers', True)),
        max_extra_jumps=max_extra_jumps,
        ignore_planetary=bool(args.get('ignore_planetary', False)),
        landing_pad=args.get('landing_pad', '') or '',
        pledged_power=args.get('pledged_power', '') or '')
    want = _limit(args, 'want', 100, 1, 10000)
    max_pages = _limit(args, 'max_pages', 25, 1, 1000)
    result = engineer_shopping.search(criteria, want=want, max_pages=max_pages, stop=args['stop'])
    results, truncated = _rows(result['rows'], args['return_rows'], args['fields'])
    stopped = bool(result.get('stopped')) or _stopped(args)
    termination = eng.Status.CANCELLED if stopped else result.get('termination', eng.Status.UNKNOWN)
    complete = not stopped and termination.success
    status = 'cancelled' if stopped and not complete else 'ok' if complete else 'partial'
    coverage = dict(
        complete=complete,
        termination=termination.value,
        reason=('Search goal met; jump estimates are route-metric estimates, not verified routes.'
                if complete else 'Stopped.' if status == 'cancelled' else
                'Candidate scan incomplete.'),
        scanned=result['scanned'], server_count=result['total'],
        returned=len(results), truncated=truncated)
    payload = dict(criteria=_clean(vars(criteria)), results=results)
    extras = dict(notes=result['notes'])
    return payload, status, coverage, extras


def _full_outfitting(args):
    options = {}
    for key in OUTFITTING_OPTIONS:
        if key in args and args[key] is not None:
            if not isinstance(args[key], bool):
                raise ValueError(f'{key} must be a boolean')
            options[key] = args[key]
    criteria = full_outfitting.build_criteria(
        args.get('reference', ''), args.get('radius'), **options)
    want = _limit(args, 'want', 50, 1, 10000)
    max_pages = _limit(args, 'max_pages', 25, 1, 1000)
    result = outfitting_snapshot.search(criteria, want=want, max_pages=max_pages,
                                        stop=args['stop'], refresh=bool(args.get('refresh', False)),
                                        progress=args.get('progress'))
    results, truncated = _rows(result['rows'], args['return_rows'], args['fields'])
    stopped = bool(result.get('stopped')) or _stopped(args)
    complete = bool(result.get('complete')) and not stopped
    status = 'ok' if complete else 'cancelled' if stopped else 'partial'
    coverage = dict(
        complete=complete,
        reason=('Local snapshot filter finished; this proves only the saved station list was filtered, not live stock.'
                if complete else 'Stopped.' if status == 'cancelled' else
                'Snapshot filter incomplete; absence of stations is unconfirmed.'),
        scanned=result.get('scanned', 0), total_snapshot_stations=result.get('total', 0),
        snapshot_created_at=result.get('snapshot_created_at'),
        catalog_revision=result.get('catalog_revision'),
        rejected=result.get('rejected', 0), uncertain=result.get('uncertain', 0),
        incomplete=result.get('incomplete', 0), condition_failures=result.get('condition_failures', 0),
        returned=len(results), truncated=truncated)
    payload = dict(criteria=_clean(result.get('criteria', vars(criteria))), results=results)
    extras = dict(notes=result.get('notes', []), errors=result.get('errors', []),
                  diagnostics=result.get('diagnostics'),
                  warnings=['Snapshot may be stale; rebuild explicitly with refresh=true (network).']
                  if not args.get('refresh') else [])
    return payload, status, coverage, extras


def _waypoint_route(args):
    groups = args.get('groups')
    if not isinstance(groups, list) or not groups:
        raise ValueError('groups must be a non-empty list of conditions or fixed-system requirements')
    criteria = waypoint_route.Criteria(
        origin=args.get('origin', ''), destination=args.get('destination', ''),
        max_extra_ly=args.get('max_extra_ly', 100),
        candidates_per_group=args.get('candidates_per_group', 12),
        max_pages=args.get('max_pages', 5)).validate()
    result = waypoint_route.search(criteria, deepcopy(groups), stop=args['stop'])
    count = len(result.get('groups', groups))
    pools = []
    pools_complete = True
    terminations = result.get('terminations', ())
    for index in range(count):
        prefix = f'{index + 1}: '
        notes = [note[len(prefix):] for note in result.get('notes', []) if note.startswith(prefix)]
        termination = terminations[index] if index < len(terminations) else eng.Status.UNKNOWN
        complete = termination.success
        pools_complete = pools_complete and complete
        pools.append(dict(group=index + 1, complete=complete, termination=termination.value, notes=notes))
    stopped = _stopped(args)
    route_found = result.get('route') is not None
    if pools_complete:
        status = 'ok'
        reason = (('No feasible route within the detour bound over complete candidate pools.'
                   if criteria.destination.strip() else
                   'No complete route over the fetched candidate pools.')
                  if not route_found else
                  'Route optimized over fully fetched candidate pools; best within the pools, not a galaxy-wide optimum.')
    else:
        status = 'cancelled' if stopped else 'partial'
        reason = ('Stopped before all candidate pools were fetched; the route may be suboptimal.'
                  if stopped else
                  'Some candidate pools are incomplete; the route may be suboptimal.')
    payload_keys = ('route', 'stops', 'total_ly', 'direct_ly', 'extra_ly', 'final_leg_ly',
                    'missing', 'endpoint_requirements', 'origin', 'destination')
    payload = {key: _clean(result[key]) for key in payload_keys if key in result}
    coverage = dict(complete=pools_complete, reason=reason, route_found=route_found, pools=pools)
    extras = dict(notes=result.get('notes', []))
    return payload, status, coverage, extras


def _colonisation(args):
    kwargs = _criteria_kwargs(colonisation_tool.Criteria, args)
    criteria = colonisation_tool.Criteria(**kwargs).validate()
    info, rows = colonisation_tool.search(criteria, stop=args['stop'])
    results, truncated = _rows(rows, args['return_rows'], args['fields'])
    stopped = _stopped(args)
    complete = bool(info.get('complete')) and not stopped
    status = 'ok' if complete else 'cancelled' if stopped else 'partial'
    coverage = dict(
        complete=complete,
        reason=info.get('reason') or ('Complete candidate scan; unknown body records are counted, not assumed eligible.'
                                      if complete else 'Stopped or incomplete scan; absence of candidates is unconfirmed.'),
        scanned=info.get('scanned', 0), server_count=info.get('total', 0),
        unknown=info.get('unknown', 0), value_field=info.get('value_field', criteria.value_field),
        returned=len(results), truncated=truncated)
    payload = dict(criteria=_clean(vars(criteria)), results=results)
    extras = {}
    return payload, status, coverage, extras


def _rare_goods(args):
    reference = str(args.get('reference', '')).strip()
    if not reference:
        raise ValueError('reference must be a rare-commodity source system')
    canonical = next((name for name in rare_goods.SOURCE_SYSTEMS
                      if name.casefold() == reference.casefold()), None)
    allow_unknown = _flag(args, 'allow_unknown_source', False)
    all_powers = _flag(args, 'all_powers', False)
    if canonical is None and not allow_unknown:
        raise ValueError(f'{reference!r} is not a known rare-commodity source system; '
                         'see options group rare_goods_sources, or pass allow_unknown_source=true')
    power = args.get('power') or powerplay_tool.POWERS[0]
    power = powerplay_tool.normalize_power(power)
    info, groups = powerplay_tool.search_powerplay(
        reference=canonical or reference, power=power,
        all_powers=all_powers,
        min_ly=_number(args.get('min_ly', 200), 'min_ly'),
        max_ly=_number(args.get('max_ly', 220), 'max_ly'),
        max_pages=_limit(args, 'max_pages', 20, 1, 1000), stop=args['stop'])
    rows = []
    for group_power, group in (groups or {}).items():
        for row in group.get('rows', []):
            rows.append(dict(row, powerplay_power=group_power, group_status=group.get('status')))
    results, truncated = _rows(rows, args['return_rows'], args['fields'])
    stopped = _stopped(args)
    complete = bool(info.get('complete')) and not stopped
    status = 'ok' if complete else 'cancelled' if stopped else 'partial'
    coverage = dict(
        complete=complete,
        reason=('Per-power candidate pages exhausted; fallback groups may still be incomplete if not all_powers.'
                if complete else 'Stopped or page limit; per-power statuses flag incompleteness.'),
        scanned=info.get('scanned', 0), unverifiable=info.get('unverifiable'),
        power=power, requested_reference=canonical or reference,
        returned=len(results), truncated=truncated)
    payload = dict(results=results)
    extras = dict(notes=info.get('notes', []), corrections=info.get('corrections', []))
    return payload, status, coverage, extras


def _carrier_parking(args):
    reference = args.get('reference')
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError('reference must be a non-empty system name')
    radius = args.get('radius', 30)
    if type(radius) not in (int, float) or not math.isfinite(radius) or not 0 < radius <= 50:
        raise ValueError('radius must be a number greater than 0 and at most 50 ly')
    info, rows = eng.carrier_parking_search(
        reference.strip(), radius_ly=radius,
        exclude_permit=_flag(args, 'exclude_permit', True),
        max_pages=_limit(args, 'max_pages', 20, 1, 1000),
        min_carriers=args.get('min_carriers'), max_carriers=args.get('max_carriers'),
        progress=args.get('progress'), stop=args['stop'])
    results, truncated = _rows(rows, args['return_rows'], args['fields'])
    stopped = _stopped(args)
    complete = bool(info.get('complete')) and not stopped
    status = 'ok' if complete else 'cancelled' if stopped else 'partial'
    coverage = dict(
        complete=complete, source='Spansh system station records',
        termination=(eng.Status.CANCELLED if stopped else info.get('termination', eng.Status.UNKNOWN)).value,
        reason=('Candidate pages exhausted.' if complete else
                'Stopped; verified results retained.' if stopped else
                'Candidate scan incomplete; results do not establish absence.'),
        scanned=info.get('scanned', 0), server_count=info.get('total'),
        unknown=info.get('unknown', 0), matched=len(rows),
        returned=len(results), truncated=truncated)
    return dict(reference=info['reference'], radius=info['radius'], results=results), status, coverage, dict(
        corrections=info.get('corrections', []),
        notes=info.get('notes', []) + [
            'Carrier counts are based on recorded station types, not live counts or available parking slots. '
            'Unknown counts are excluded when count bounds are supplied; unknown permit status is excluded '
            'when exclude_permit is true.'])


def _midpoint(args):
    info, rows = eng.midpoint_search(
        args.get('system_a', ''), args.get('system_b', ''),
        want=_limit(args, 'want', 20, 1, 200),
        populated_only=_flag(args, 'populated_only', False),
        exclude_permit=_flag(args, 'exclude_permit', False),
        max_pages=_limit(args, 'max_pages', 10, 1, 100),
        stop=args['stop'])
    results, truncated = _rows(rows, args['return_rows'], args['fields'])
    stopped = _stopped(args)
    complete = bool(info.get('complete')) and not stopped
    status = 'ok' if complete else 'cancelled' if stopped else 'partial'
    coverage = dict(
        complete=complete,
        reason=('Candidate pages exhausted near the midpoint.' if complete else
                'Stopped.' if status == 'cancelled' else
                'Page limit reached; systems slightly nearer the midpoint may be missing.'),
        a=info.get('a'), b=info.get('b'), ab_ly=info.get('ab'),
        midpoint=list(info['mid']) if info.get('mid') is not None else None,
        returned=len(results), truncated=truncated)
    payload = dict(results=results)
    extras = {}
    return payload, status, coverage, extras


def _get_system_bgs(args):
    result = bgs_tool.lookup(args.get('system'), stop=args['stop'])
    complete = result.pop('complete')
    fetched_at = result.pop('fetched_at')
    system = result['system']
    warnings = ([f"System name {system['requested']!r} was corrected to {system['name']!r}."]
                if system['corrected'] else [])
    coverage = dict(complete=complete, source='Spansh', fetched_at=fetched_at,
                    corrected=system['corrected'],
                    faction_count=len(result['factions']) if result['factions'] is not None else None,
                    reason=('Faction records returned by Spansh; data may be incomplete or stale.'
                            if complete else 'Faction records are missing or malformed.'))
    return result, 'ok' if complete else 'partial', coverage, dict(
        warnings=warnings,
        notes=['Faction influence and states are a Spansh snapshot, not live BGS or confirmed conflict zones.'])


def _resolve_system(args):
    name = str(args.get('name', '')).strip()
    if not name:
        raise ValueError('name must be a non-empty system name')
    canonical, coords, fixed = eng.resolve_ref(name)
    payload = dict(system=canonical, coords=dict(zip(('x', 'y', 'z'), coords)),
                   corrected=bool(fixed), source='Spansh')
    return payload, 'ok', dict(complete=True), dict(
        warnings=[f'Corrected {name!r} to {canonical!r}.'] if fixed else [])


def _search_material_traders(args):
    reference = str(args.get('reference', '')).strip()
    if not reference:
        raise ValueError('reference must be a non-empty system name')
    radius = args.get('radius', 200)
    if type(radius) not in (int, float) or not math.isfinite(radius) or radius <= 0:
        raise ValueError('radius must be a positive number')
    data = material_traders.search(reference, radius)
    rows, truncated = _rows(data['rows'], args['return_rows'], args['fields'])
    return dict(reference=data['reference'], corrected=data['corrected'], results=rows), 'ok', dict(
        complete=True, source='local Spansh station snapshot', snapshot=data['metadata'],
        returned=len(rows), truncated=truncated), dict(notes=[
            'Per type, prefer arrival within 5000 ls unless it adds over 100 ly compared with the nearest farther station; '
            'unknown arrival distances are excluded. Station services may change.'])


def _search_technology_brokers(args):
    reference = args.get('reference')
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError('reference must be a non-empty system name')
    radius = args.get('radius')
    if radius is not None and (type(radius) not in (int, float) or not math.isfinite(radius) or radius <= 0):
        raise ValueError('radius must be a positive number')
    data = technology_brokers.search(reference.strip(), radius)
    meta = data['metadata']
    complete = all(meta.get('coverage', {}).get(kind) is True for kind in technology_brokers.KINDS)
    rows, truncated = _rows(data['rows'], args['return_rows'], args['fields'])
    return dict(reference=data['reference'], corrected=data['corrected'], results=rows), (
        'ok' if complete else 'partial'), dict(
        complete=complete, source='local technology broker snapshot', snapshot=meta,
        returned=len(rows), truncated=truncated), dict(notes=[
            'Nearest eligible station per category in the local directory, not guaranteed live; '
            'prefer arrival within 5000 ls unless it costs over 100 ly extra.',
            'The fixed rescue-ship directory is assumed complete, not independently verified or live.'])


def _refresh_material_traders(args):
    metadata = material_traders.refresh(stop=args['stop'])
    return dict(snapshot=metadata), 'ok', dict(complete=True, source='Spansh'), {}


def _read_current_system(args):
    directory = args.get('directory') or journal_location.default_directory()
    location = journal_location.read_current_system(directory)
    payload = dict(system=location.system, timestamp=location.timestamp,
                   filename=location.filename, source='Elite Dangerous Journal',
                   note='Last confirmed Journal position event, not live telemetry.')
    return payload, 'ok', dict(complete=True), {}


def _capabilities(_args):
    payload = dict(
        interface_version=INTERFACE_VERSION,
        application_version=app_metadata.PROJECT_VERSION,
        operations=[dict(name=name, description=OPERATIONS[name]['description'],
                         network=bool(OPERATIONS[name].get('network', True)))
                    for name in sorted(OPERATIONS)],
        limits=dict(default_return_rows=DEFAULT_RETURN_ROWS, max_return_rows=MAX_RETURN_ROWS,
                    deadline_seconds='optional, 0 < seconds <= 86400',
                    fields='optional, non-empty list of row keys for the projection'),
        output='compact, standard (default), or full; explicit fields take precedence',
        notes=['Results are data snapshots with provenance, not live mission-board or stock guarantees.',
               'status=partial means coverage is incomplete, not that nothing exists.',
               'Human-facing note text follows the core and is currently Chinese.'])
    return payload, 'ok', dict(complete=True), {}


def _describe(args):
    name = args.get('operation')
    if name not in OPERATIONS:
        raise ValueError(f'Unknown operation {name!r}; see capabilities')
    spec = OPERATIONS[name]
    payload = dict(operation=name, description=spec['description'],
                   arguments=spec['schema'],
                   network='usually required' if spec.get('network', True) else 'not required')
    return payload, 'ok', dict(complete=True), {}


OPERATIONS = build_registry(sys.modules[__name__])


def log_call(event, operation, response=None, details=None):
    """Append a privacy-limited CLI lifecycle record without affecting stdout."""
    try:
        record = dict(timestamp=datetime.now(timezone.utc).isoformat(), event=event,
                      pid=os.getpid(), operation=operation if operation in OPERATIONS else None)
        if details:
            allowed = ('phase', 'page', 'pages', 'page_size', 'scanned', 'hits', 'total',
                       'server_count', 'rows', 'seconds', 'exception_type', 'radius',
                       'population_min', 'population_upper', 'stopped', 'paused')
            record.update({key: value for key, value in details.items() if key in allowed})
        if response is not None:
            coverage = response.get('coverage') or {}
            error = response.get('error') or {}
            record.update(status=response.get('status'), seconds=(response.get('timings') or {}).get('seconds'),
                          error_code=error.get('code'), exception_type=error.get('exception_type'),
                          complete=coverage.get('complete'), scanned=coverage.get('scanned'),
                          returned=coverage.get('returned'), server_count=coverage.get('server_count'))
        log_dir = os.environ.get('ELITE_FILTER_CLI_LOG_DIR')
        if log_dir:
            directory = Path(log_dir).expanduser()
            directory.mkdir(parents=True, exist_ok=True)
            path = str(directory / 'agent_cli.log.jsonl')
        else:
            path = runtime_paths.data_file('agent_cli.log.jsonl')
        line = (json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError) as exc:
        print(f'CLI log unavailable: {type(exc).__name__}', file=sys.stderr)
