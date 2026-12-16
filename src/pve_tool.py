"""Pirate massacre candidates, not a live mission-board API.

EDTools supplies source/target pairs and explicit RES/CNB records. Spansh
supplies current minor-faction/control data when additional filters need it.
Rings imply a candidate RES by user preference, not a confirmed/Low RES.
"""
import math
import json
import re
import urllib.parse
import urllib.request
from http_client import read_bytes
import urllib.error
import time
import threading
from copy import deepcopy
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from html import unescape

import filter_engine as eng
from spansh_records import exact_system
import pve_cache
import pve_access
import edtools_snapshot
import system_snapshot

# Explicit resource avoids Apache MultiViews negotiating pve.json vs pve.php.
BASE = 'https://edtools.cc/pve.php'
GLOBAL_RADIUS = 1_000_000_000  # Covers the galaxy; local radius=0 has NO distance filter.
PAIRS_URL = 'https://edtools.cc/pve.json'
SITES_URL = 'https://edtools.cc/res.json'
HEADERS = ['Distance', 'Source System', 'L-Pad', 'M-pad', 'P-pad',
           'Fed', 'Imp', 'All', 'Ind', 'Target/Sources', 'RES/rings']
NOTE = ('Candidates, not guaranteed live missions. EDTools pairs/site records may be stale; '
        'Spansh non-Anarchy faction counts estimate potential issuers, not actual mission availability. '
        'Verify BGS state, reputation and missions in game. Rings are treated as inferred RES by user preference; missing data remains Unknown.')


class _Cancelled(Exception):
    pass


class PageDownloadError(OSError):
    def __init__(self, code, url):
        self.code, self.url = code, url
        super().__init__(f'EDTools HTTP {code}: {url}. Open this page in a browser and import the saved HTML if the server remains unavailable.')


@dataclass(frozen=True)
class Criteria:
    reference: str = 'Sol'
    radius: float = 50
    min_factions: int = 0
    min_federation: int = 0
    min_empire: int = 0
    source_faction: str = ''
    source_controller: str = ''
    target_controller: str = ''
    power: str = ''
    power_scope: str = 'source'
    prefer_low: bool = True
    cnb_fallback: bool = True
    source_pad: str = ''
    source_station_max_ls: float | None = None
    target_ring_max_ls: float | None = None
    search_mode: str = 'missions'
    site_type: str = 'any'

    def validate(self):
        if self.search_mode not in ('missions', 'res_systems', 'expanded'):
            raise ValueError('Unknown PvE search mode.')
        if self.site_type not in ('any', 'confirmed', 'low', 'reg', 'high', 'haz'):
            raise ValueError('Unknown RES site type.')
        if not isinstance(self.reference, str) or not self.reference.strip():
            raise ValueError('Enter a reference system (also used to sort unlimited searches).')
        if isinstance(self.radius, bool) or not isinstance(self.radius, (int, float)) or not math.isfinite(self.radius) or self.radius < 0:
            raise ValueError('Radius must be finite and >= 0; 0 means unlimited.')
        for value in (self.min_factions, self.min_federation, self.min_empire):
            if type(value) is not int or not 0 <= value <= 8:
                raise ValueError('Faction minima must be integers from 0 to 8.')
        if self.power_scope not in ('source', 'target', 'both'):
            raise ValueError('Power scope must be source, target or both.')
        for value in (self.source_faction, self.source_controller, self.target_controller, self.power):
            if not isinstance(value, str):
                raise ValueError('Faction/Power filters must be strings.')
        if type(self.prefer_low) is not bool or type(self.cnb_fallback) is not bool:
            raise ValueError('Site preferences must be booleans.')
        if self.source_pad not in ('', 'S', 'M', 'L'):
            raise ValueError('Source landing pad must be S, M, L or unrestricted.')
        for value in (self.source_station_max_ls, self.target_ring_max_ls):
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError('Station/ring distance must be finite and >= 0; leave blank for unrestricted.')
        return self


class PveTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = False
        self.found = False
        self.rows, self.header = [], []
        self.row, self.cell = None, None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'table' and attrs.get('id') == 'sys_tbl':
            self.active = self.found = True
        if not self.active:
            return
        if tag == 'tr':
            self.row = []
        elif tag in ('th', 'td'):
            self.cell = {'text': [], 'names': [], 'heading': tag == 'th'}
        elif self.cell is not None and 'data-clipboard-text' in attrs:
            self.cell['names'].append(attrs['data-clipboard-text'])

    def handle_data(self, data):
        if self.active and self.cell is not None:
            self.cell['text'].append(data)

    def handle_endtag(self, tag):
        if not self.active:
            return
        if tag in ('th', 'td') and self.cell is not None:
            if self.row is None:
                raise ValueError('PvE cell outside a table row.')
            self.cell['text'] = ''.join(self.cell['text']).strip()
            self.row.append(self.cell)
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            if self.row and self.row[0]['heading']:
                self.header = [c['text'] for c in self.row]
            elif self.row:
                self.rows.append(self.row)
            self.row = None
        elif tag == 'table':
            self.active = False


def parse_page(html):
    parser = PveTable()
    parser.feed(html)
    if not parser.found or parser.header != HEADERS or parser.active or parser.cell is not None or parser.row is not None:
        raise ValueError('EDTools PvE table missing or schema changed; cannot treat this as no matches.')
    declared = re.search(r'rows:\s*((?:\d{1,3}(?:,\d{3})+|\d+))(?![\d,])', html)
    if not declared or int(declared.group(1).replace(',', '')) != len(parser.rows):
        raise ValueError('Missing/mismatched page row count; truncated data cannot confirm no RES matches.')
    coverage = re.search(r'Systems within ([\d.,eE+\-]+) ly from ([^<]+):\s*</', html)
    if not coverage:
        raise ValueError('Missing reference/radius metadata; page coverage cannot be verified.')
    radius = float(coverage.group(1).replace(',', ''))
    if not math.isfinite(radius) or radius < 0:
        raise ValueError('Invalid page radius.')
    rows = []
    for cells in parser.rows:
        if len(cells) != len(HEADERS):
            raise ValueError('Unexpected PvE row width; partial rows are not silently skipped.')
        source = (cells[1]['names'] or [cells[1]['text']])[0].strip()
        target = (cells[9]['names'] or [cells[9]['text'].split(' / ')[0]])[0].strip()
        distance = float(cells[0]['text'].replace(',', ''))
        counts = [int(cells[i]['text'].replace(',', '') or '0') for i in (5, 6, 7, 8)]
        if not source or not target or not math.isfinite(distance) or distance < 0 or min(counts) < 0:
            raise ValueError('Invalid PvE row.')
        tokens = set(re.split(r'[,;/\s]+', cells[10]['text'].casefold()))
        ring_match = re.fullmatch(r'(\d+)\s+rings?', cells[10]['text'].strip(), re.I)
        rings = int(ring_match.group(1)) if ring_match else (0 if cells[10]['text'].strip().casefold() == 'no rings' else None)
        sites = tokens & {'haz', 'high', 'reg', 'low', 'res'}
        rows.append(dict(source=source, target=target, distance=distance,
                         federation=counts[0], empire=counts[1], factions=sum(counts),
                         res_types=sorted(sites), cnb='cnb' in tokens,
                          site_record=cells[10]['text'], ring_count=rings, count_source='EDTools',
                         source_controller='', target_controller='', source_power='', target_power='',
                         source_updated='', target_updated=''))
    return {'reference': unescape(coverage.group(2)).strip(), 'radius': radius, 'rows': rows}


def page_url(criteria, reference=None):
    criteria.validate()
    return BASE + '?' + urllib.parse.urlencode(dict(
        s=reference or criteria.reference.strip(), md=GLOBAL_RADIUS if criteria.radius == 0 else max(30, criteria.radius)))


def fetch_page(criteria, reference, refresh=False):
    # All radii use the complete manual snapshot, not radius-specific HTML.
    # refresh only refreshes dynamic data; EDTools installation is explicit.
    import edtools_snapshot
    with edtools_snapshot.scope():
        pairs, sites = fetch_dataset(PAIRS_URL), fetch_dataset(SITES_URL)
        page = dataset_page(pairs, sites, reference, eng.get_system_coords(reference))
        page['cache'] = [dataset_cache_info(url) for url in (PAIRS_URL, SITES_URL)]
        return page


def _download_page(url):
    request = urllib.request.Request(url, headers={
        'User-Agent': 'EliteDangerousFilter/next-release', 'Accept': 'text/html'})
    try:
        body = read_bytes(request, timeout=60, limit=64 * 1024 * 1024, opener=urllib.request.urlopen)
    except urllib.error.HTTPError as exc:
        raise PageDownloadError(exc.code, request.full_url) from exc
    if len(body) > 64 * 1024 * 1024:
        raise ValueError('PvE page exceeds 64 MiB; coverage is unverified, not an empty result.')
    return parse_page(body.decode('utf-8-sig'))


_dataset_metadata = threading.local()


def dataset_cache_info(url):
    return dict(getattr(_dataset_metadata, 'records', {}).get(url, {}), url=url)


def fetch_dataset(url, refresh=False):
    import edtools_snapshot
    value, metadata = edtools_snapshot.get(url)
    if not hasattr(_dataset_metadata, 'records'):
        _dataset_metadata.records = {}
    _dataset_metadata.records[url] = metadata
    return value


def _download_dataset(url):
    request = urllib.request.Request(url, headers={
        'User-Agent': 'EliteDangerousFilter/next-release', 'Accept': 'application/json'})
    try:
        body = read_bytes(request, timeout=60, limit=64 * 1024 * 1024, opener=urllib.request.urlopen)
    except urllib.error.HTTPError as exc:
        raise PageDownloadError(exc.code, request.full_url) from exc
    if len(body) > 64 * 1024 * 1024:
        raise ValueError('EDTools JSON exceeds 64 MiB; dataset completeness is unverified.')
    return validate_dataset(url, json.loads(body.decode('utf-8-sig')))


def validate_dataset(url, data):
    if not isinstance(data, dict) or not data:
        raise ValueError('EDTools catalogue missing or invalid; not cached.')
    for name, record in data.items():
        if url == PAIRS_URL:
            _pair_fields(name, record)
        elif url == SITES_URL:
            if not isinstance(name, str) or not name.strip():
                raise ValueError('Invalid site name; not cached.')
            _site_fields(record)
    return data


def _pair_fields(source, record):
    if not isinstance(source, str) or not source.strip() or not isinstance(record, dict):
        raise ValueError('Invalid source catalogue record.')
    target = record.get('target')
    if not isinstance(target, str) or not target.strip():
        raise ValueError('Missing target in source catalogue.')
    try:
        xyz = tuple(float(record[key]) for key in ('x', 'y', 'z'))
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError('Missing/invalid source coordinates; cannot verify coverage.') from exc
    if not all(math.isfinite(v) for v in xyz):
        raise ValueError('Non-finite source coordinates.')
    counts = [record.get(key, 0) for key in ('Federation', 'Empire', 'Alliance', 'Independent')]
    if any(type(value) is not int or value < 0 for value in counts):
        raise ValueError('Invalid source faction count.')
    return target, xyz, counts


def _site_fields(known):
    if not isinstance(known, dict) or any(not isinstance(known.get(key), str) for key in ('haz', 'high', 'reg', 'low')):
        raise ValueError('Invalid RES record; cannot verify site availability.')
    if type(known.get('beac')) is not int or known['beac'] not in (0, 1):
        raise ValueError('Invalid CNB record.')
    levels = [key for key in ('haz', 'high', 'reg', 'low') if known[key].strip()]
    cnb = known['beac'] == 1
    return levels, cnb, [f'{key}: {known[key]}' for key in levels] + (['CNB'] if cnb else [])


def dataset_page(pairs, sites, reference, coordinates):
    """Join explicit site records to the full public source/target catalogue.

    Ring count t_r is an inferred RES, never a confirmed Low. Infinite coverage
    means all records in this catalogue, not all actual systems in the galaxy.
    """
    if not isinstance(pairs, dict) or not pairs or not isinstance(sites, dict) or not sites:
        raise ValueError('EDTools pair/site catalogue missing or invalid.')
    coordinates = tuple(float(value) for value in coordinates)
    if len(coordinates) != 3 or not all(math.isfinite(v) for v in coordinates):
        raise ValueError('Reference coordinates invalid.')
    sites_by_name = {name.casefold(): record for name, record in sites.items()}
    rows = []
    for source, record in pairs.items():
        target, xyz, counts = _pair_fields(source, record)
        known = sites_by_name.get(target.casefold())
        levels, cnb, evidence = [], False, []
        if known is not None:
            levels, cnb, evidence = _site_fields(known)
        rows.append(dict(source=source, target=target, distance=eng.dist3(xyz, coordinates),
                         federation=counts[0], empire=counts[1], factions=sum(counts),
                          res_types=levels, cnb=cnb,
                          ring_count=record.get('t_r') if type(record.get('t_r')) is int and record['t_r'] >= 0 else None,
                          site_record='; '.join(evidence) or (str(record['t_r']) + ' rings' if type(record.get('t_r')) is int and record['t_r'] >= 0 else 'Unknown'),
                         count_source='EDTools JSON', source_controller='', target_controller='',
                         source_power='', target_power='', source_updated='', target_updated=''))
    return dict(reference=reference, radius=math.inf, rows=rows,
                dataset_source='EDTools pve.json + res.json')


def system_details(name, refresh=False, require_stations=False):
    ttl = 300 if require_stations else 24 * 60 * 60
    if not refresh:
        hit, value = pve_cache.peek('system-access-v3:' + name.casefold(), ttl)
        if hit:
            return value
        if not require_stations:
            try:
                shared = system_snapshot.load(name, ttl)
                if shared is not None:
                    return _detail_fields(shared)
            except Exception:
                pass
    return pve_cache.cached('system-access-v3:' + name.casefold(),
                            lambda: _system_details(name), ttl, refresh)[0]


def _system_details(name):
    fetched_at = time.time()
    row = exact_system(name, size=100)
    if row is None:
        raise ValueError(f'No exact Spansh system record for {name!r}; control data is unknown.')
    try:
        system_snapshot.save([row], 'systems/search', fetched_at)
    except Exception:
        pass
    return _detail_fields(row)


def _detail_fields(row):
    result = {key: row[key] for key in ('name', 'controlling_minor_faction', 'controlling_power',
                                      'minor_faction_presences', 'updated_at') if key in row}
    if isinstance(row.get('stations'), list):
        result['station_schema'] = 2
        result['stations'] = [{key: station[key] for key in ('name', 'real_name', 'type', 'services', 'distance_to_arrival',
                               'has_large_pad', 'small_pads', 'medium_pads', 'large_pads') if key in station}
                              if isinstance(station, dict) else station for station in row['stations']]
    return result


_controller_metadata = {}
_power_metadata = {}


def _canonical_controller_name(name):
    # Spansh's controller filter is case-sensitive. Only repair casing of an
    # exact full name, never accept fuzzy suggestions or rewrite Criteria/UI.
    import faction_options
    return next((value for value in faction_options._fetch(name)
                 if equal(value, name)), None)


def controller_systems(name, refresh=False, stop=None):
    """Complete paginated controller query; count may be capped, never used to stop."""
    def load():
        systems, seen = {}, set()
        requested = name.strip()
        def fetch_rows(page):
            if stop is not None and stop.is_set():
                raise _Cancelled()
            data = eng._http_json(eng.SPansh_BASE + '/systems/search', {
                'filters': {'controlling_minor_faction': {'value': [requested]}}, 'size': 500, 'page': page},
                timeout=30, compressed=True)
            rows = data.get('results') if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ValueError('Invalid controller-system response; coverage is unknown.')
            return rows
        for page in range(100):
            if stop is not None and stop.is_set():
                raise _Cancelled()
            rows = fetch_rows(page)
            if not rows and page == 0:
                if stop is not None and stop.is_set():
                    raise _Cancelled()
                formal = _canonical_controller_name(requested)
                if formal and formal != requested:
                    requested = formal
                    rows = fetch_rows(page)
            if not rows:
                return systems
            added = 0
            for row in rows:
                if not isinstance(row, dict) or not row.get('name') or 'controlling_minor_faction' not in row:
                    raise ValueError('Controller-system fields missing; cannot prefilter.')
                key = row['name'].casefold()
                if key not in seen:
                    seen.add(key)
                    added += 1
                if equal(row['controlling_minor_faction'], name):
                    systems[key] = _detail_fields(row)
            if not added:
                raise ValueError('Controller-system pages repeated; coverage incomplete.')
            if len(rows) < 500:
                return systems
        raise ValueError('Controller-system page limit reached; coverage incomplete.')
    value, metadata = pve_cache.cached('controller:' + name.casefold(), load, 300, refresh)
    _controller_metadata[name.casefold()] = dict(metadata, faction=name)
    return value


def power_systems(name, refresh=False, stop=None, progress=None, workers=4):
    """Fetch controlling Power records in pages, never per catalogue system.

    The associated `power` list is deliberately not used. Only a complete,
    validated result is persisted; cancellation and repeated pages fail closed.
    """
    from powerplay_tool import normalize_power
    requested = normalize_power(name)
    reporter = ProgressReporter(progress)
    def load():
        systems, seen = {}, set()
        worker_count = max(1, min(4, workers))
        def fetch(page):
            if stop is not None and stop.is_set():
                raise _Cancelled()
            return eng._http_json(eng.SPansh_BASE + '/systems/search', {
                'filters': {'controlling_power': {'value': [requested]}},
                'size': 500, 'page': page}, timeout=30, compressed=True)
        # Read pages in order, with at most four in flight. A short/empty page
        # ends coverage, not the potentially capped `count`. Speculative pages
        # beyond that boundary are ignored; no unbounded task submission.
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            for start in range(0, 100, worker_count):
                futures = []
                try:
                    for page in range(start, min(start + worker_count, 100)):
                        if stop is not None and stop.is_set():
                            raise _Cancelled()
                        futures.append((page, pool.submit(fetch, page)))
                    for page, future in futures:
                        if stop is not None and stop.is_set():
                            raise _Cancelled()
                        data = future.result()
                        rows = data.get('results') if isinstance(data, dict) else None
                        if not isinstance(rows, list):
                            raise ValueError('Invalid controlling-Power response; coverage is unknown.')
                        if not rows:
                            return systems
                        added = 0
                        for row in rows:
                            if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name'] or 'controlling_power' not in row:
                                raise ValueError('Controlling-Power fields missing; cannot prefilter.')
                            key = row['name'].casefold()
                            if key not in seen:
                                seen.add(key)
                                added += 1
                            if equal(row['controlling_power'], requested):
                                systems[key] = _detail_fields(row)
                        if not added:
                            raise ValueError('Controlling-Power pages repeated; coverage incomplete.')
                        reporter.emit(f'控制 Power 分页：{requested}；第 {page + 1} 页；已读取 {len(seen)} 个星系', page == 0)
                        if len(rows) < 500:
                            return systems
                finally:
                    for _, future in futures:
                        future.cancel()
        raise ValueError('Controlling-Power page limit reached; coverage incomplete.')
    value, metadata = pve_cache.cached('controlling-power:' + requested.casefold(), load, 300, refresh)
    _power_metadata[name.casefold()] = dict(metadata, power=requested)
    return value


def site_kind(row):
    rings = row.get('ring_count')
    # Confirmed absence of rings rules out RES, even in stale site records.
    # CNB does not depend on rings and remains independently eligible.
    if type(rings) is int and rings == 0:
        return 'cnb' if row.get('cnb') else 'none'
    if row.get('res_types'):
        return 'res'
    if type(rings) is int and rings > 0:
        return 'rings'
    if row.get('cnb'):
        return 'cnb'
    return 'unknown' if rings is None else 'none'


class ProgressReporter:
    def __init__(self, callback, interval=0.15):
        self.callback, self.interval, self.last = callback, interval, 0

    def emit(self, text, force=False):
        now = time.monotonic()
        if self.callback and (force or now - self.last >= self.interval):
            self.last = now
            self.callback(text)


def eligible_factions(system):
    factions = system.get('minor_faction_presences')
    if not isinstance(factions, list):
        raise ValueError('Minor-faction data is missing; availability cannot be inferred.')
    names, eligible = set(), []
    for faction in factions:
        if not isinstance(faction, dict) or not faction.get('name'):
            raise ValueError('Incomplete minor-faction record.')
        key = faction['name'].casefold()
        if key in names:
            continue
        names.add(key)
        if not faction.get('government') or not faction.get('allegiance'):
            raise ValueError('Missing faction government/allegiance; counts are unknown.')
        if faction['government'].casefold() != 'anarchy':
            eligible.append(faction)
    return eligible


def equal(actual, requested):
    return str(actual or '').strip().casefold() == requested.strip().casefold()


@edtools_snapshot.query_scope
def search(criteria, *, page=None, page_loader=fetch_page, details_loader=system_details,
            resolver=eng.resolve_ref, stop=None, progress=None, refresh=False, workers=None,
            controller_loader=None, power_loader=None, ring_loader=None,
            systems_loader=None, dataset_loader=None, include_cnb_candidates=False, on_results=None):
    criteria.validate()  # Invalid inputs cause zero network requests.
    if criteria.search_mode == 'expanded':
        from res_systems import merge_results, annotate_source_controllers
        try:
            legacy_info, legacy_rows = search(replace(criteria, search_mode='missions'),
                page=page, page_loader=page_loader, details_loader=details_loader, resolver=resolver,
                stop=stop, progress=progress, refresh=refresh, workers=workers,
                controller_loader=controller_loader, power_loader=power_loader, ring_loader=ring_loader,
                include_cnb_candidates=criteria.cnb_fallback)
        except Exception as exc:
            legacy_info, legacy_rows = dict(complete=False, errors=[str(exc)], notes=[]), []
        extra_info, extra_rows = search(replace(criteria, search_mode='res_systems'), resolver=resolver,
            stop=stop, progress=progress, refresh=refresh, ring_loader=ring_loader,
            systems_loader=systems_loader, dataset_loader=dataset_loader)
        info, rows = merge_results(criteria, legacy_info, legacy_rows, extra_info, extra_rows)
        annotation_started = time.monotonic()
        annotate_source_controllers(rows, info, details_loader=details_loader, stop=stop,
                                    refresh=refresh, progress=progress)
        info['timings']['total'] += time.monotonic() - annotation_started
        if on_results is not None and rows:
            on_results(deepcopy(rows))
        return info, rows
    if criteria.search_mode == 'res_systems':
        from res_systems import search as search_res_systems
        info, rows = search_res_systems(criteria, resolver=resolver, stop=stop, progress=progress,
                                   refresh=refresh, ring_loader=ring_loader,
                                   systems_loader=systems_loader, dataset_loader=dataset_loader)
        if on_results is not None and rows:
            on_results(deepcopy(rows))
        return info, rows
    return _MissionSearch(
        criteria, page, page_loader, details_loader, resolver, stop, progress, refresh,
        workers, controller_loader, power_loader, ring_loader, include_cnb_candidates, on_results,
    ).run()


class _MissionSearch:
    """One mission query, including its detail cache, evidence and streaming state."""

    def __init__(self, criteria, page, page_loader, details_loader, resolver, stop, progress, refresh,
                 workers, controller_loader, power_loader, ring_loader, include_cnb_candidates, on_results):
        self.criteria = criteria
        self.page = page
        self.page_loader = page_loader
        self.details_loader = details_loader
        self.resolver = resolver
        self.stop = stop
        self.progress = progress
        self.refresh = refresh
        self.workers = workers
        self.controller_loader = controller_loader
        self.power_loader = power_loader
        self.ring_loader = ring_loader
        self.include_cnb_candidates = include_cnb_candidates
        self.on_results = on_results

    def run(self):
        if not self._prepare():
            return {'complete': False, 'scanned': 0, 'errors': [], 'mode': 'stopped', 'notes': [NOTE]}, []
        stage = time.monotonic()
        self._load_filters()
        self._select_candidates()
        self.timings['prefilter'] = time.monotonic() - stage
        self._scan()
        self._verify_rings()
        return self._finish()

    def _prepare(self):
        self.started = time.monotonic()
        self.reporter = ProgressReporter(self.progress)
        self.timings = {}
        default_workers = 4 if self.details_loader is system_details else 1
        self.worker_count = max(1, min(4, self.workers if self.workers is not None else default_workers))
        if self.stop is not None and self.stop.is_set():
            return False
        if self.page is not None and equal(self.page['reference'], self.criteria.reference):
            # Imported distances already refer to this exact name; no coordinate lookup
            # is needed. Site-only imported searches can therefore work offline.
            reference = self.page['reference']
        else:
            self.reporter.emit('解析参考星系…', True)
            reference, _, _ = self.resolver(self.criteria.reference)
        if self.stop is not None and self.stop.is_set():
            return False
        self.timings['resolve'] = time.monotonic() - self.started
        stage = time.monotonic()
        self.reporter.emit('获取配对与地点数据（优先有效缓存）…', True)
        if self.page is None:
            options = {'refresh': self.refresh} if self.page_loader is fetch_page else {}
            self.page = self.page_loader(self.criteria, reference, **options)
        self.timings['dataset'] = time.monotonic() - stage
        if not equal(self.page['reference'], reference):
            raise ValueError('Imported page reference differs from the selected reference system.')
        required = GLOBAL_RADIUS if self.criteria.radius == 0 else self.criteria.radius
        if self.page['radius'] < required:
            raise ValueError('PvE page covers a smaller radius. Import/query a larger page; do not infer no RES matches.')
        self.info = dict(reference=reference, radius=self.criteria.radius, complete=True, scanned=0,
                    errors=[], mode='RES', notes=[NOTE], candidates=len(self.page['rows']),
                    timings=self.timings, dataset_cache=self.page.get('cache', []), controller_cache=[], power_cache=[],
                    diagnostics=dict(catalogue_pairs=len(self.page['rows']), radius_rejected=0, no_site=0,
                                     controller_rejected=0, power_rejected=0, other_filters_rejected=0, unknown_sites=0))
        self.cache = {}
        self.res, self.cnb, self.unknown = [], [], []
        self.diagnostics = self.info['diagnostics']
        self.station_filter = bool(self.criteria.source_pad or self.criteria.source_station_max_ls is not None)
        self.needs_source = bool(self.station_filter or self.criteria.source_faction or self.criteria.source_controller or
                            self.criteria.min_factions or self.criteria.min_federation or self.criteria.min_empire or
                            self.criteria.power and self.criteria.power_scope in ('source', 'both'))
        self.needs_target = bool(self.criteria.target_controller or self.criteria.power and self.criteria.power_scope in ('target', 'both'))
        return True

    def _load_filters(self):
        self.controller_maps = {}
        self.power_maps = {}
        self.requested_power = self.criteria.power
        bulk = self.controller_loader or (controller_systems if self.details_loader is system_details else None)
        if bulk:
            for side, faction in (('source', self.criteria.source_controller), ('target', self.criteria.target_controller)):
                if faction:
                    if self.stop is not None and self.stop.is_set():
                        self.info['complete'] = False
                        break
                    self.reporter.emit('按控制派系批量预筛选：' + faction, True)
                    try:
                        mapping = bulk(faction, refresh=self.refresh, stop=self.stop) if bulk is controller_systems else bulk(faction)
                    except _Cancelled:
                        self.info['complete'] = False
                        break
                    if bulk is controller_systems:
                        self.info['controller_cache'].append(_controller_metadata[faction.casefold()].copy())
                    self.controller_maps[side] = mapping
                    self.cache.update(mapping)
                    self.diagnostics[side + '_controller_systems'] = len(mapping)
                    self.diagnostics[side + '_catalogue_overlap'] = sum(row[side].casefold() in mapping for row in self.page['rows'])
                    if side == 'source':
                        covered = {row['source'].casefold() for row in self.page['rows']}
                        self.diagnostics['controlled_sources_not_in_catalogue'] = sum(key not in covered for key in mapping)
        power_bulk = self.power_loader or (power_systems if self.details_loader is system_details else None)
        if self.criteria.power and power_bulk and (self.stop is None or not self.stop.is_set()):
            self.reporter.emit('按控制 Power 批量预筛选：' + self.criteria.power, True)
            try:
                mapping = (power_bulk(self.criteria.power, refresh=self.refresh, stop=self.stop, progress=self.reporter.emit)
                           if power_bulk is power_systems else power_bulk(self.criteria.power))
            except _Cancelled:
                self.info['complete'] = False
            else:
                if power_bulk is power_systems:
                    metadata = _power_metadata[self.criteria.power.casefold()].copy()
                    self.info['power_cache'].append(metadata)
                    self.requested_power = metadata['power']
                self.cache.update(mapping)
                self.diagnostics['power_controlled_systems'] = len(mapping)
                for side in ('source', 'target'):
                    if self.criteria.power_scope in (side, 'both'):
                        self.power_maps[side] = mapping
                        self.diagnostics[side + '_power_catalogue_overlap'] = sum(row[side].casefold() in mapping for row in self.page['rows'])

    def _select_candidates(self):
        seen = set()
        self.candidates = []
        for original in self.page['rows']:
            key = (original['source'].casefold(), original['target'].casefold())
            if key in seen:
                continue
            seen.add(key)
            if self.criteria.radius > 0 and original['distance'] > self.criteria.radius:
                self.diagnostics['radius_rejected'] += 1
                continue
            if any(original[side].casefold() not in mapping for side, mapping in self.controller_maps.items()):
                self.diagnostics['controller_rejected'] += 1
                continue
            if any(original[side].casefold() not in mapping for side, mapping in self.power_maps.items()):
                self.diagnostics['power_rejected'] += 1
                continue
            kind = site_kind(original)
            if kind == 'none' or kind == 'cnb' and not self.criteria.cnb_fallback:
                self.diagnostics['no_site'] += 1
                continue
            self.candidates.append(original)
        self.diagnostics['details_candidates'] = len(self.candidates)
        if self.station_filter:
            # Old cached bulk records contain only BGS fields. Upgrade only matching
            # sources, never mistake omitted station data for an empty station list.
            for row in self.candidates:
                key = row['source'].casefold()
                if key in self.cache and ('stations' not in self.cache[key] or self.details_loader is system_details and self.cache[key].get('station_schema') != 2):
                    del self.cache[key]

        self.timings['details'] = 0.0
        self.info['detail_requests'] = 0

    def load(self, name):
        return (system_details(name, refresh=self.refresh, require_stations=self.station_filter)
                if self.details_loader is system_details else self.details_loader(name))

    def prefetch(self, names, pool):
        """Only a small current batch, deduplicated against this query's cache."""
        unique = {name.casefold(): name for name in names if name.casefold() not in self.cache}
        if not unique or self.stop is not None and self.stop.is_set():
            return
        started_details = time.monotonic()
        pending = {}
        iterator = iter(unique.items())
        try:
            def submit_next():
                if self.stop is not None and self.stop.is_set():
                    return
                item = next(iterator, None)
                if item is not None:
                    key, name = item
                    pending[pool.submit(self.load, name)] = key
                    self.info['detail_requests'] += 1
            for _ in range(self.worker_count):
                submit_next()
            while pending and (self.stop is None or not self.stop.is_set()):
                ready, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in ready:
                    key = pending.pop(future)
                    try:
                        self.cache[key] = future.result()
                    except Exception as exc:
                        self.cache[key] = exc
                    self.reporter.emit(f"查询派系详情：{self.info['detail_requests']} 个星系")
                    submit_next()
        finally:
            for future in pending:
                future.cancel()
            self.timings['details'] += time.monotonic() - started_details

    def details(self, name):
        if self.stop is not None and self.stop.is_set():
            raise _Cancelled()
        key = name.casefold()
        if key not in self.cache:
            started_details = time.monotonic()
            self.info['detail_requests'] += 1
            try:
                self.cache[key] = self.load(name)
            except Exception as exc:
                self.cache[key] = exc
            finally:
                self.timings['details'] += time.monotonic() - started_details
        if isinstance(self.cache[key], Exception):
            raise self.cache[key]
        return self.cache[key]

    def rejected(self, reason):
        self.diagnostics['other_filters_rejected'] += 1
        self.diagnostics[reason] = self.diagnostics.get(reason, 0) + 1

    def source_matches(self, row):
        if self.needs_source:
            source = self.details(row['source'])
            row.update(source_controller=source.get('controlling_minor_faction', ''),
                       source_power=source.get('controlling_power', ''), source_updated=source.get('updated_at', ''))
            if self.criteria.source_faction:
                presences = source.get('minor_faction_presences')
                if not isinstance(presences, list):
                    raise ValueError('Source faction presence data missing.')
                if not any(equal(f.get('name'), self.criteria.source_faction) for f in presences if isinstance(f, dict)):
                    self.rejected('source_presence_rejected')
                    return False
            if self.criteria.source_controller:
                if not row['source_controller']:
                    raise ValueError('Source controlling faction unknown.')
                if not equal(row['source_controller'], self.criteria.source_controller):
                    self.rejected('source_controller_rejected')
                    return False
            if self.criteria.min_factions or self.criteria.min_federation or self.criteria.min_empire:
                eligible = eligible_factions(source)
                row.update(factions=len(eligible),
                           federation=sum(equal(f['allegiance'], 'Federation') for f in eligible),
                           empire=sum(equal(f['allegiance'], 'Empire') for f in eligible), count_source='Spansh estimate')
            if self.criteria.power and self.criteria.power_scope in ('source', 'both'):
                if 'controlling_power' not in source:
                    raise ValueError('Source controlling Power data missing.')
                if not equal(row['source_power'], self.requested_power):
                    self.rejected('source_power_rejected')
                    return False
            if self.station_filter:
                station = pve_access.station_match(source, self.criteria.source_pad, self.criteria.source_station_max_ls)
                if station is None:
                    self.rejected('source_station_rejected')
                    return False
                row.update(station)
        if (row['factions'] < self.criteria.min_factions or row['federation'] < self.criteria.min_federation
                or row['empire'] < self.criteria.min_empire):
            self.rejected('faction_minima_rejected')
            return False
        return True

    def source_survivors(self):
        # Unlimited radius still visits every candidate; the bound is on work
        # in flight, never on catalogue coverage. Serial callers retain lazy I/O.
        batch_size = self.worker_count * 2 if self.worker_count > 1 else 1
        self.diagnostics['detail_batch_size'] = batch_size
        with ThreadPoolExecutor(max_workers=self.worker_count) as pool:
            for start in range(0, len(self.candidates), batch_size):
                if self.stop is not None and self.stop.is_set():
                    return
                batch = self.candidates[start:start + batch_size]
                if self.needs_source and self.worker_count > 1:
                    self.prefetch((row['source'] for row in batch), pool)
                survivors = []
                for original in batch:
                    if self.stop is not None and self.stop.is_set():
                        return
                    self.info['scanned'] += 1
                    self.reporter.emit(f"Checking {self.info['scanned']}/{len(self.candidates)}: {original['source']} → {original['target']}")
                    if self.stop is not None and self.stop.is_set():
                        return
                    row = dict(original)
                    try:
                        if self.source_matches(row):
                            survivors.append(row)
                    except _Cancelled:
                        self.info['complete'] = False
                        return
                    except Exception as exc:
                        self.info['complete'] = False
                        self.info['errors'].append(f"{row['source']} → {row['target']}: {exc}")
                if self.needs_target and self.worker_count > 1:
                    self.prefetch((row['target'] for row in survivors), pool)
                yield from survivors

    def emit(self, rows):
        if self.on_results is None:
            return
        batch = []
        for row in rows:
            key = (row['source'].casefold(), row['target'].casefold())
            if key not in self.emitted:
                self.emitted.add(key)
                batch.append(deepcopy(row))
        if batch:
            self.on_results(batch)

    def _scan(self):
        self.emitted = set()
        stage = time.monotonic()
        self.reporter.emit(f'本地复核：{len(self.candidates)} 条候选…', True)
        with closing(self.source_survivors()) as survivors:
            for row in survivors:
                if self.stop is not None and self.stop.is_set():
                    self.info['complete'] = False
                    self.info['notes'].append('Stopped; CNB fallback suppressed because RES absence is unconfirmed.')
                    break
                try:
                    if self.needs_target:
                        target = self.details(row['target'])
                        row.update(target_controller=target.get('controlling_minor_faction', ''),
                                   target_power=target.get('controlling_power', ''), target_updated=target.get('updated_at', ''))
                        if self.criteria.target_controller:
                            if not row['target_controller']:
                                raise ValueError('Target controlling faction unknown.')
                            if not equal(row['target_controller'], self.criteria.target_controller):
                                self.rejected('target_controller_rejected')
                                continue
                        if self.criteria.power and self.criteria.power_scope in ('target', 'both'):
                            if 'controlling_power' not in target:
                                raise ValueError('Target controlling Power data missing.')
                            if not equal(row['target_power'], self.requested_power):
                                self.rejected('target_power_rejected')
                                continue
                except _Cancelled:
                    self.info['complete'] = False
                    break
                except Exception as exc:
                    self.info['complete'] = False
                    self.info['errors'].append(f"{row['source']} → {row['target']}: {exc}")
                    continue
                kind = site_kind(row)
                row['site'] = ('RES Low' if 'low' in row['res_types'] else 'RES') if kind == 'res' else {
                    'rings': 'RES（星环推定）', 'cnb': 'CNB', 'unknown': '情况未知'}[kind]
                row['site_evidence'] = kind
                (self.res if kind in ('res', 'rings') else self.cnb if kind == 'cnb' else self.unknown).append(row)
                if kind in ('res', 'rings') and self.criteria.target_ring_max_ls is None:
                    self.emit([row])
        if self.stop is not None and self.stop.is_set():
            self.info['complete'] = False
            self.info['notes'].append('Stopped; partial results only, no CNB fallback.')
        self.timings['scan'] = max(0.0, time.monotonic() - stage - self.timings['details'])

    def _verify_rings(self):
        stage = time.monotonic()
        stopped = self.stop is not None and self.stop.is_set()
        if self.criteria.target_ring_max_ls is None:
            if self.unknown and not stopped:
                self._resolve_unknown_sites()
        elif stopped:
            self.res, self.unknown, self.cnb = [], [], []
            self.info['complete'] = False
        else:
            self._filter_ring_distance()
        self.timings['rings'] = time.monotonic() - stage

    def _ring_data(self, rows):
        names = [row['target'] for row in rows]
        if self.ring_loader is not None:
            return self.ring_loader(names)
        return pve_access.ring_distances(names, refresh=self.refresh, stop=self.stop,
                                         progress=self.reporter.emit)

    def _resolve_unknown_sites(self):
        # Unknown EDTools sites are checked even without an arrival-distance limit.
        # Do not infer absence from failed requests, empty system coverage or bad data.
        self.reporter.emit('用 Spansh 复核未知目标星环…', True)
        try:
            ring_data = self._ring_data(self.unknown)
        except Exception as exc:
            self.info['complete'] = False
            self.info['errors'].append('Spansh ring verification: ' + str(exc))
            ring_data = {}
        remaining = []
        for row in self.unknown:
            record = ring_data.get(row['target'].casefold(), {})
            distance = pve_access.arrival(record.get('distance'))
            if record.get('has_rings') is True or distance is not None:
                row.update(site='RES（星环推定）', site_evidence='rings',
                           target_ring_body=record.get('body', ''),
                           site_record=row.get('site_record', '') + '; Spansh: rings found')
                if distance is not None:
                    row['target_ring_ls'] = distance
                self.res.append(row)
            elif record.get('seen') and not record.get('uncertain'):
                self.rejected('target_no_rings')
            else:
                remaining.append(row)
        self.unknown = remaining

    def _filter_ring_distance(self):
        matched = self.res + self.unknown + self.cnb
        if not matched:
            return
        self.reporter.emit('查询目标星环距离…', True)
        try:
            ring_data = self._ring_data(matched)
        except InterruptedError:
            self.info['complete'] = False
            ring_data = {}
        # Network/schema errors propagate; they must not produce an empty
        # "complete" query or incorrectly permit CNB fallback.
        self.res, self.unknown, self.cnb = [], [], []
        for row in matched:
            record = ring_data.get(row['target'].casefold(), {})
            distance = pve_access.arrival(record.get('distance'))
            if distance is not None and distance <= self.criteria.target_ring_max_ls:
                row.update(target_ring_ls=distance, target_ring_body=record.get('body', ''))
                if row['site_evidence'] not in ('res', 'rings'):
                    row.update(site='RES（星环推定）', site_evidence='rings')
                self.res.append(row)
            elif not record.get('seen') or record.get('uncertain'):
                self.info['complete'] = False
                self.info['errors'].append(row['target'] + ': Ring arrival distance unknown; cannot confirm this filter.')
            else:
                self.rejected('target_ring_rejected')

    def _finish(self):
        if self.stop is not None and self.stop.is_set():
            self.info['complete'] = False
        result = self.res + self.unknown
        if self.unknown:
            self.info['mode'] = 'RES + Unknown' if self.res else 'Unknown'
        if not self.res and not self.unknown and self.criteria.cnb_fallback and self.info['complete']:
            result, self.info['mode'] = self.cnb, 'CNB'
        elif not self.res and not self.info['complete']:
            self.info['notes'].append('Data incomplete; CNB fallback suppressed, no confirmed absence of RES matches.')
        if self.unknown:
            self.info['notes'].append('Unknown site data is shown, not treated as confirmed RES absence; CNB fallback suppressed if no RES matches.')
        if self.include_cnb_candidates:
            result = self.res + self.unknown + self.cnb
        self.diagnostics['unknown_sites'] = len(self.unknown)
        self.diagnostics['data_errors'] = len(self.info['errors'])
        self.info['notes'].append('Coverage/filter diagnostics: ' + json.dumps(self.diagnostics, ensure_ascii=False))
        self.info['confirmed_res'] = sum(row['site_evidence'] == 'res' for row in self.res)
        self.info['inferred_res'] = sum(row['site_evidence'] == 'rings' for row in self.res)
        self.timings['total'] = time.monotonic() - self.started
        result.sort(key=lambda r: (2 if r['site_evidence'] == 'unknown' else 0 if self.criteria.prefer_low and r['site'] == 'RES Low' else 1,
                                   r['distance'], r['source'].casefold(), r['target'].casefold()))
        self.info['hits'] = len(result)
        self.emit(result)
        self.reporter.emit(f"检索完成：{len(result)} 条结果；耗时 {self.timings['total']:.2f} 秒", True)
        return self.info, result
