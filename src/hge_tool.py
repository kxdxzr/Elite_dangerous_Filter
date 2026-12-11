"""HGE candidates using user-supplied rules, never a live signal/spawn claim.

Allegiance and current states must belong to the named controlling faction in
the same system record. Pending/recovering and unrelated factions do not count.
Freshness is system-record updated_at, NOT an independently dated faction fact.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import math
import time

import filter_engine as eng


RULES = {
    'federal': (('Core Dynamics Composites', 'Proprietary Composites'),
                ('Federation',), ('Election', 'None')),
    'military': (('Military Grade Alloys', 'Military Supercapacitors'),
                 ('Independent', 'Alliance'), ('War', 'Civil War')),
    'improvised': (('Improvised Components',), ('Independent', 'Alliance'), ('Civil Unrest',)),
    'imperial': (('Imperial Shielding',), ('Empire',), ('Election', 'None')),
    'pharmaceutical': (('Pharmaceutical Isolators',), ('Independent', 'Alliance'), ('Outbreak',)),
    'proto_heat': (('Proto Heat Radiators', 'Proto Light Alloys'), ('Independent', 'Alliance'), ('Boom',)),
    'proto_radiolic': (('Proto Radiolic Alloys',), ('Independent', 'Alliance'), ('Boom',)),
}
MATERIAL_LABELS = {'all': '全部材料', **{key: ' / '.join(rule[0]) for key, rule in RULES.items()}}
POPULATION_OPTIONS = {
    '不限': None, '人口大于 0': 0, '至少 100 万': 1_000_000,
    '至少 1000 万': 10_000_000, '至少 1 亿': 100_000_000,
    '至少 10 亿': 1_000_000_000, '至少 100 亿': 10_000_000_000,
}
FRESHNESS_OPTIONS = {
    '近 1 小时': 1, '近 3 小时': 3, '近 6 小时': 6, '近 12 小时': 12,
    '近 24 小时': 24, '近 48 小时': 48, '近 72 小时': 72,
    '近 7 天': 168, '不限': None,
}
DEFAULT_RADIUS = 50
FALLBACK_RADIUS = 100
DEFAULT_POPULATION = '至少 100 亿'
FALLBACK_POPULATION = '至少 100 万'


@dataclass(frozen=True)
class Criteria:
    reference: str = 'Sol'
    radius: float = DEFAULT_RADIUS
    material: str = 'federal'
    population: str = DEFAULT_POPULATION
    freshness: str = '近 24 小时'
    want: int = 100
    max_pages: int = 25
    require_manufactured_trader: bool = False

    def validate(self):
        if not isinstance(self.reference, str) or not self.reference.strip():
            raise ValueError('请填写参考星系')
        if isinstance(self.radius, bool) or not math.isfinite(float(self.radius)) or float(self.radius) <= 0:
            raise ValueError('HGE 搜索半径必须大于零')
        if self.material not in MATERIAL_LABELS:
            raise ValueError('请选择 HGE 材料')
        if self.population not in POPULATION_OPTIONS or self.freshness not in FRESHNESS_OPTIONS:
            raise ValueError('请选择有效的人口和时效档位')
        if any(type(v) is not int or not 1 <= v <= 10000 for v in (self.want, self.max_pages)):
            raise ValueError('结果数和页数必须为 1~10000 的整数')
        if type(self.require_manufactured_trader) is not bool:
            raise ValueError('人造材料商人选项必须为布尔值')
        return self


def timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    except ValueError:
        return None


def current_states(record):
    """An empty/missing list is not evidence of None; explicit None is required."""
    states = set()
    state = record.get('state')
    if isinstance(state, str) and state.strip():
        states.add(state.strip())
    if 'active_states' in record:
        if not isinstance(record['active_states'], list):
            return None
        for value in record['active_states']:
            value = value.get('name') if isinstance(value, dict) else value
            if not isinstance(value, str) or not value.strip():
                return None
            states.add(value.strip())
    states = {s.casefold() for s in states}
    if states - {'none'}:
        states.discard('none')
    return frozenset(states) or None


def controller_evidence(row):
    name = row.get('controlling_minor_faction')
    records = row.get('minor_faction_presences')
    if not isinstance(name, str) or not name.strip() or not isinstance(records, list):
        return None
    evidence = set()
    for record in records:
        if not isinstance(record, dict) or str(record.get('name', '')).strip().casefold() != name.strip().casefold():
            continue
        allegiance = record.get('allegiance')
        states = current_states(record)
        if not isinstance(allegiance, str) or not allegiance.strip() or not states:
            return None
        evidence.add((allegiance.strip().casefold(), states))
    # Conflicting duplicate records are unknown, not an opportunity to cherry-pick.
    if len(evidence) != 1:
        return None
    allegiance, states = next(iter(evidence))
    return name.strip(), allegiance, states


def candidate(row, criteria, now):
    population = row.get('population')
    minimum = POPULATION_OPTIONS[criteria.population]
    if minimum is not None:
        if (type(population) not in (int, float) or not math.isfinite(population)
                or population < minimum or minimum == 0 and population == 0):
            return None
    stamp = timestamp(row.get('updated_at'))
    hours = FRESHNESS_OPTIONS[criteria.freshness]
    age = (now - stamp).total_seconds() if stamp is not None else None
    if hours is not None and (age is None or not 0 <= age <= hours * 3600):
        return None
    controller = controller_evidence(row)
    if controller is None:
        return None
    name, allegiance, states = controller
    matched, matched_states = [], set()
    for key, (materials, allegiances, required_states) in RULES.items():
        if criteria.material not in ('all', key):
            continue
        matching = {s for s in required_states if s.casefold() in states}
        if allegiance in {a.casefold() for a in allegiances} and matching:
            matched.extend(materials)
            matched_states.update(matching)
    if not matched:
        return None
    return dict(materials=matched, controller=name, allegiance=allegiance.title(),
                states=sorted(matched_states), updated_at=row.get('updated_at'),
                age_hours=age / 3600 if age is not None and age >= 0 else None)


def find_manufactured_trader(system, *, max_pages=25, stop=None, page_size=100):
    """Fresh station evidence in this exact system; unknown is never a hit."""
    name = system.get('name')
    if not isinstance(name, str) or not name.strip():
        return None
    seen = set()
    for page in range(max_pages):
        if stop is not None and stop.is_set():
            raise InterruptedError('Search cancelled; results are incomplete.')
        data = eng._http_json(eng.SPansh_BASE + '/stations/search', {
            'filters': {'system_name': {'value': [name]},
                        'material_trader': {'value': ['Manufactured']}},
            'size': page_size, 'page': page}, compressed=True)
        if stop is not None and stop.is_set():
            raise InterruptedError('Search cancelled; results are incomplete.')
        rows = data.get('results') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError('Invalid material-trader station response.')
        added = 0
        for station in rows:
            if not isinstance(station, dict):
                continue
            ident = tuple(str(station.get(key, '')) for key in ('system_name', 'name', 'id'))
            if ident in seen:
                continue
            seen.add(ident)
            added += 1
            if (not isinstance(station.get('name'), str) or not station['name'].strip()
                    or str(station.get('system_name', '')).strip().casefold() != name.strip().casefold()
                    or str(station.get('material_trader', '')).strip().casefold() != 'manufactured'):
                continue
            if (system.get('id64') is not None and station.get('system_id64') is not None
                    and str(system['id64']) != str(station['system_id64'])):
                continue
            if stop is not None and stop.is_set():
                raise InterruptedError('Search cancelled; results are incomplete.')
            return dict(name=station['name'], system_name=station['system_name'],
                        material_trader='Manufactured', updated_at=station.get('updated_at'))
        if rows and not added:
            raise ValueError('Repeated material-trader station page.')
        if len(rows) < page_size:
            return None
    raise ValueError('Material-trader station page limit reached; evidence incomplete.')


def _search_once(criteria, *, stop=None, progress=None, now=None, population_upper=None, radius_lower=None,
                 trace=None, on_results=None, search_want=None, exclude_keys=None):
    conditions = [dict(type='distance', ref_system=criteria.reference.strip(),
                       min_ly=radius_lower, max_ly=float(criteria.radius), mode='inside')]
    minimum = POPULATION_OPTIONS[criteria.population]
    if minimum is not None:
        conditions.append(dict(field='population', op='>' if minimum == 0 else '>=', text=minimum))
    if population_upper is not None:
        conditions.append(dict(field='population', op='<', text=population_upper))
    hours = FRESHNESS_OPTIONS[criteria.freshness]
    if hours is not None:
        conditions.append(dict(field='last_updated_at', op='>=', text=(now - timedelta(hours=hours)).isoformat()))
    # Use the system's allegiance to reduce paging. Missing or inconsistent
    # top-level data can exclude a valid controller; verify the controller
    # locally and keep state local because singular state filters miss matches.
    allegiances = sorted({allegiance for key, (_, allowed, _) in RULES.items()
                          if criteria.material in ('all', key) for allegiance in allowed})

    def fetch(url, payload):
        payload = dict(payload, filters=dict(payload['filters']))
        payload['filters']['allegiance'] = {'value': allegiances}
        if hours is not None:
            # Keep a generous margin on both sides; candidate() still applies
            # the exact freshness rule, including rejection of future records.
            utc_now = now.astimezone(timezone.utc)
            lower = utc_now - timedelta(hours=hours, days=1)
            upper = utc_now + timedelta(days=1)
            payload['filters']['updated_at'] = {
                'comparison': '<=>',
                'value': [lower.strftime('%Y-%m-%dT%H:%M:%SZ'),
                          upper.strftime('%Y-%m-%dT%H:%M:%SZ')]}
        started = time.monotonic()
        if trace:
            trace('request_start', page=payload.get('page'), page_size=payload.get('size'))
        try:
            response = eng._http_json(url, payload, compressed=True)
        except Exception as exc:
            if trace:
                trace('request_error', page=payload.get('page'),
                      seconds=round(time.monotonic() - started, 3),
                      exception_type=type(exc).__name__)
            raise
        if trace:
            trace('request_finish', page=payload.get('page'),
                  seconds=round(time.monotonic() - started, 3),
                  server_count=response.get('count') if isinstance(response, dict) else None,
                  rows=len(response['results']) if isinstance(response, dict)
                  and isinstance(response.get('results'), list) else None)
        return response

    def verify(row):
        if exclude_keys and _system_key(row) in exclude_keys:
            return False
        evidence = candidate(row, criteria, now)
        if evidence is None:
            return False
        if criteria.require_manufactured_trader:
            if stop is not None and stop.is_set():
                return False  # No new network checks after the deadline.
            eng._report(progress, '正在核实人造材料商人…')
            try:
                trader = find_manufactured_trader(row, max_pages=criteria.max_pages, stop=stop)
            except InterruptedError:
                if stop is None or not stop.is_set():
                    raise
                return False
            except ValueError:
                note = '部分候选的人造材料商人资料无法核实，未计入结果'
                if note not in notes:
                    notes.append(note)
                return False
            if trader is None:
                return False
            evidence['manufactured_trader'] = trader
        row['_hge'] = evidence
        return True

    checkpoint, notes = {}, []
    rows, total, scanned = eng.search('systems', conditions, want=search_want or criteria.want,
                                      max_pages=criteria.max_pages, row_filter=verify,
                                      stop=stop, progress=progress, notes=notes, resume=checkpoint,
                                      http=fetch, finish_received_page=True, on_results=on_results)
    if checkpoint.get('error'):
        notes = [n for n in notes if n != '网络暂时异常，已保留核实结果；可继续检索']
        notes.append('网络暂时异常，已保留核实结果；重新查询获取最新候选')
    return dict(rows=rows, total=total, scanned=scanned, notes=notes,
                fetched_at=now.isoformat(), criteria=criteria,
                paused=bool(checkpoint.get('paused')), error=checkpoint.get('error', ''),
                stopped=bool(stop is not None and stop.is_set()))


def _system_key(row):
    ident = row.get('id64')
    if ident is not None:
        return ('id64', ident)
    return ('name', row.get('name'), row.get('x'), row.get('y'), row.get('z'))


def _merge_results(base, extra, want):
    rows = list(base['rows'])
    seen = {_system_key(row) for row in rows}
    for row in extra['rows']:
        if len(rows) >= want:
            break
        key = _system_key(row)
        if key in seen:
            continue
        seen.add(key)
        rows.append(row)
    notes = list(base['notes'])
    for note in extra['notes']:
        if note not in notes:
            notes.append(note)
    base.update(
        rows=rows,
        scanned=base['scanned'] + extra['scanned'],
        total=max(base['total'], extra['total']),
        notes=notes,
        fetched_at=extra['fetched_at'],
        criteria=extra['criteria'],
        paused=extra['paused'],
        error=extra['error'],
        stopped=extra['stopped'])
    return base


def _short(result, criteria, stop):
    return (len(result['rows']) < criteria.want
            and not result['stopped'] and not result['paused'] and not result['error']
            and not (stop is not None and stop.is_set()))


def _exhausted(result):
    """Only a genuinely exhausted, uncapped pool can safely be excluded later."""
    total = result.get('total')
    return (not result.get('stopped') and not result.get('paused') and not result.get('error')
            and isinstance(total, (int, float)) and 0 <= total < 10000
            and '候选分页已取完' in result.get('notes', ()))


def search(criteria, *, stop=None, progress=None, now=None,
           fallback_radius=FALLBACK_RADIUS, fallback_population=FALLBACK_POPULATION,
           fallback_from_radius=DEFAULT_RADIUS, trace=None, on_results=None):
    criteria.validate()
    if fallback_radius is not None:
        if (isinstance(fallback_radius, bool) or not math.isfinite(float(fallback_radius))
                or float(fallback_radius) <= 0):
            raise ValueError('回退搜索半径必须大于零')
    if fallback_population is not None and (
            not isinstance(fallback_population, str)
            or fallback_population not in POPULATION_OPTIONS):
        raise ValueError('请选择有效的人口回退档位')
    now = now or datetime.now(timezone.utc)
    emitted = set()
    def emit(rows):
        for row in rows:
            key = _system_key(row)
            if key not in emitted and len(emitted) < criteria.want:
                emitted.add(key)
                on_results([row])

    if trace:
        trace('stage_start', radius=criteria.radius, population_min=POPULATION_OPTIONS[criteria.population])
    primary = _search_once(criteria, stop=stop, progress=progress, now=now,
                           **({'on_results': emit} if on_results else {}),
                           **({'trace': trace} if trace else {}))
    if trace:
        trace('stage_finish', radius=criteria.radius, population_min=POPULATION_OPTIONS[criteria.population],
              scanned=primary['scanned'], hits=len(primary['rows']), stopped=primary['stopped'],
              paused=primary['paused'])
    primary_hits, primary_scanned = len(primary['rows']), primary['scanned']
    if not _short(primary, criteria, stop):
        return primary

    stages, stage_notes = [], []
    base = criteria
    radius = float(criteria.radius)
    if (fallback_radius is not None and radius == float(fallback_from_radius)
            and float(fallback_radius) > radius):
        base = replace(criteria, radius=float(fallback_radius))
        stages.append(base)
        stage_notes.append(f'{radius:g} ly 内结果不足，已扩大到 {float(fallback_radius):g} ly')
    if (base.population == DEFAULT_POPULATION and fallback_population is not None
            and fallback_population != base.population):
        target = POPULATION_OPTIONS[fallback_population]
        thresholds = [(label, value) for label, value in POPULATION_OPTIONS.items()
                      if value is not None and 0 < value < POPULATION_OPTIONS[base.population]
                      and (target is None or value >= target)]
        thresholds.sort(key=lambda item: item[1], reverse=True)
        labels = [label for label, _ in thresholds]
        if fallback_population not in labels:
            labels.append(fallback_population)
        previous = base.population
        for label in labels:
            stages.append(replace(base, population=label))
            stage_notes.append(f'{float(base.radius):g} ly 内人口{previous}的结果不足，'
                               f'已回退到{label}')
            previous = label
    if not stages:
        return primary

    combined, stage_info, applied_notes = primary, [], []
    covered, previous = _exhausted(primary), criteria
    for stage, note in zip(stages, stage_notes):
        if not _short(combined, criteria, stop):
            break
        eng._report(progress, note + '…')
        previous_min = POPULATION_OPTIONS[previous.population]
        current_min = POPULATION_OPTIONS[stage.population]
        upper = (previous_min if covered and float(previous.radius) == float(stage.radius)
                 and previous_min is not None and current_min is not None
                 and current_min < previous_min else None)
        radius_lower = (max(0.0, float(previous.radius) - 0.001)
                        if covered and previous.population == stage.population
                        and float(previous.radius) < float(stage.radius) else None)
        try:
            if trace:
                trace('stage_start', radius=stage.radius, population_min=current_min, population_upper=upper)
            extra = _search_once(stage, stop=stop, progress=progress, now=now,
                                 population_upper=upper,
                                 search_want=criteria.want - len(combined['rows']),
                                 exclude_keys={_system_key(row) for row in combined['rows']},
                                 **({'radius_lower': radius_lower} if radius_lower is not None else {}),
                                 **({'on_results': emit} if on_results else {}),
                                 **({'trace': trace} if trace else {}))
        except Exception as exc:
            if trace:
                trace('stage_error', exception_type=type(exc).__name__)
            combined['error'] = str(exc)
            combined['notes'].append(
                f'回退到 {float(stage.radius):g} ly / {stage.population} 时出错：{exc}；保留已核实结果')
            break
        if trace:
            trace('stage_finish', radius=stage.radius, population_min=current_min,
                  scanned=extra['scanned'], hits=len(extra['rows']),
                  stopped=extra['stopped'], paused=extra['paused'])
        stage_info.append(dict(radius=stage.radius, population=stage.population,
                               hits=len(extra['rows']), scanned=extra['scanned'],
                               paused=extra['paused'], error=extra['error'],
                               stopped=extra['stopped']))
        applied_notes.append(note)
        covered = _exhausted(extra) and (upper is None or covered)
        previous = stage
        combined = _merge_results(combined, extra, criteria.want)
    if stage_info:
        combined['fallback'] = dict(
            requested_population=criteria.population,
            applied_population=combined['criteria'].population,
            requested_radius=criteria.radius,
            applied_radius=combined['criteria'].radius,
            requested_want=criteria.want,
            primary_hits=primary_hits,
            primary_scanned=primary_scanned,
            stages=stage_info)
        notes = []
        for note in (*applied_notes, *combined['notes']):
            if note not in notes:
                notes.append(note)
        combined['notes'] = notes
    return combined
