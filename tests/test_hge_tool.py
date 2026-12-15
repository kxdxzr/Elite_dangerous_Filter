import copy
from datetime import datetime, timedelta, timezone
import threading
from search_status import Status
import unittest
from unittest.mock import patch
from urllib.error import URLError

import filter_engine as eng
import hge_tool as tool


NOW = datetime(2026, 10, 31, 12, tzinfo=timezone.utc)


def system(allegiance='Federation', state='Election', **changes):
    row = dict(id64=1, name='Candidate', x=1, y=0, z=0, population=10_000_000_000,
               controlling_minor_faction='Controller', allegiance='Empire',
               controlling_minor_faction_state='None', updated_at=NOW.isoformat(),
               minor_faction_presences=[dict(name='Controller', allegiance=allegiance, state=state)])
    row.update(changes)
    return row


class HgeToolTests(unittest.TestCase):
    def setUp(self):
        # Existing engine tests exercise the uncached path independently.
        load = patch.object(tool.hge_cache, 'load', return_value=[])
        save = patch.object(tool.hge_cache, 'save')
        load.start()
        save.start()
        self.addCleanup(load.stop)
        self.addCleanup(save.stop)

    def test_every_user_rule_and_all_materials(self):
        for key, (materials, allegiances, states) in tool.RULES.items():
            for allegiance in allegiances:
                for state in states:
                    with self.subTest(key=key, allegiance=allegiance, state=state):
                        result = tool.candidate(system(allegiance, state), tool.Criteria(material=key), NOW)
                        self.assertEqual(result['materials'], list(materials))
                        self.assertEqual(result['allegiance'], allegiance)
        result = tool.candidate(system('Independent', 'Boom'), tool.Criteria(material='all'), NOW)
        self.assertEqual(result['materials'], ['Proto Heat Radiators', 'Proto Light Alloys', 'Proto Radiolic Alloys'])
        self.assertIsNone(tool.candidate(system('Federation', 'Boom'), tool.Criteria(material='proto_radiolic'), NOW))

    def test_only_named_controller_not_system_or_unrelated_faction(self):
        row = system('Independent', 'Outbreak')
        row['minor_faction_presences'].append(dict(name='Other', allegiance='Federation', state='Election'))
        self.assertIsNone(tool.candidate(row, tool.Criteria(), NOW))
        self.assertIsNotNone(tool.candidate(row, tool.Criteria(material='pharmaceutical'), NOW))
        for change in (dict(controlling_minor_faction=None), dict(minor_faction_presences=[]),
                       dict(minor_faction_presences=None), dict(controlling_minor_faction='Wrong controller')):
            self.assertIsNone(tool.candidate(system(**change), tool.Criteria(), NOW))

    def test_none_requires_positive_evidence_not_missing_or_pending(self):
        for state in (None, '', 'Unknown'):
            row = system(state=state)
            row['minor_faction_presences'][0].update(active_states=[], pending_states=['Election'],
                                                     recovering_states=['Election'])
            self.assertIsNone(tool.candidate(row, tool.Criteria(), NOW))
        self.assertIsNotNone(tool.candidate(system(state='None'), tool.Criteria(), NOW))
        row = system(state='None')
        row['minor_faction_presences'][0]['active_states'] = ['Boom']
        self.assertIsNone(tool.candidate(row, tool.Criteria(), NOW))

    def test_secondary_active_states_and_conflicting_duplicates(self):
        row = system('Alliance', 'Boom')
        row['minor_faction_presences'][0]['active_states'] = [{'name': 'War'}]
        self.assertIsNotNone(tool.candidate(row, tool.Criteria(material='military'), NOW))
        duplicate = copy.deepcopy(row['minor_faction_presences'][0])
        row['minor_faction_presences'].append(duplicate)
        self.assertIsNotNone(tool.candidate(row, tool.Criteria(material='military'), NOW))
        duplicate['allegiance'] = 'Federation'
        self.assertIsNone(tool.candidate(row, tool.Criteria(material='military'), NOW))
        self.assertIsNone(tool.current_states({'state': 'None', 'active_states': 'bad'}))

    def test_age_boundaries_unknown_future_and_timezone(self):
        criteria = tool.Criteria(freshness='近 1 小时')
        self.assertIsNotNone(tool.candidate(system(updated_at=(NOW - timedelta(hours=1)).isoformat()), criteria, NOW))
        for stamp in (None, 'bad', (NOW - timedelta(hours=1, seconds=1)).isoformat(),
                      (NOW + timedelta(seconds=1)).isoformat()):
            self.assertIsNone(tool.candidate(system(updated_at=stamp), criteria, NOW))
        self.assertIsNotNone(tool.candidate(system(updated_at=None), tool.Criteria(freshness='不限'), NOW))
        self.assertEqual(tool.timestamp('2026-10-31T13:00:00+01:00'), NOW)

    def test_population_thresholds_and_unknown(self):
        criteria = tool.Criteria(population='至少 100 万')
        self.assertIsNotNone(tool.candidate(system(population=1_000_000), criteria, NOW))
        for value in (999_999, None, True, '1000000', float('inf'), -1):
            self.assertIsNone(tool.candidate(system(population=value), criteria, NOW))
        self.assertIsNone(tool.candidate(system(population=0), tool.Criteria(), NOW))
        self.assertIsNone(tool.candidate(system(population=1_000_000), tool.Criteria(), NOW))
        self.assertIsNotNone(tool.candidate(system(population=10_000_000_000), tool.Criteria(), NOW))
        self.assertIsNotNone(tool.candidate(system(population=None), tool.Criteria(population='不限'), NOW))

    def test_default_radius_and_population_fallback_ladder(self):
        self.assertEqual(tool.Criteria().radius, 50)
        self.assertEqual(tool.Criteria().population, '至少 100 亿')
        rich = system(name='Rich', id64=1, population=20_000_000_000)
        wide = system(name='Wide Rich', id64=2, x=80, population=10_000_000_000)
        modest = system(name='Modest', id64=3, x=90, population=1_000_000)
        responses = [dict(count=1, results=[rich]),
                     dict(count=2, results=[rich, wide]),
                     dict(count=2, results=[rich, wide]),
                     dict(count=2, results=[rich, wide]),
                     dict(count=2, results=[rich, wide]),
                     dict(count=3, results=[rich, wide, modest])]
        bounds, radii = [], []

        def http(url, payload, **kwargs):
            bounds.append(payload['filters']['population']['value'][0])
            radii.append(payload['filters']['distance']['max'])
            return copy.deepcopy(responses.pop(0))

        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', side_effect=http):
            result = tool.search(tool.Criteria(want=3), now=NOW)
        self.assertEqual([row['name'] for row in result['rows']],
                         ['Rich', 'Wide Rich', 'Modest'])
        self.assertEqual(bounds, [10_000_000_000, 10_000_000_000, 1_000_000_000,
                                  100_000_000, 10_000_000, 1_000_000])
        self.assertEqual(radii, [50.0, 100.0, 100.0, 100.0, 100.0, 100.0])
        self.assertEqual(result['criteria'].radius, 100.0)
        self.assertEqual(result['criteria'].population, '至少 100 万')
        self.assertEqual(result['fallback']['requested_radius'], 50)
        self.assertEqual(result['fallback']['applied_radius'], 100.0)
        self.assertEqual(result['fallback']['primary_hits'], 1)
        self.assertEqual(result['fallback']['primary_scanned'], 1)
        self.assertEqual([stage['radius'] for stage in result['fallback']['stages']],
                         [100.0] * 5)
        self.assertEqual([stage['population'] for stage in result['fallback']['stages']],
                         ['至少 100 亿', '至少 10 亿', '至少 1 亿', '至少 1000 万', '至少 100 万'])
        self.assertIn('50 ly 内结果不足，已扩大到 100 ly', result['notes'])
        self.assertIn('100 ly 内人口至少 1000 万的结果不足，已回退到至少 100 万',
                      result['notes'])

    def test_population_fallback_stops_at_first_sufficient_threshold(self):
        rich = system(name='Rich', id64=1)
        billion = system(name='Billion', id64=2, population=1_000_000_000)
        responses = [dict(count=1, results=[rich]), dict(count=1, results=[rich]),
                     dict(count=2, results=[rich, billion])]
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json',
                             side_effect=lambda *a, **k: copy.deepcopy(responses.pop(0))) as http:
            result = tool.search(tool.Criteria(want=2), now=NOW)
        self.assertEqual(http.call_count, 3)
        self.assertEqual(result['criteria'].population, '至少 10 亿')
        self.assertEqual([row['name'] for row in result['rows']], ['Rich', 'Billion'])

    def test_population_bands_only_after_complete_uncapped_scan(self):
        calls = []
        def once(criteria, **kwargs):
            calls.append((criteria.population, kwargs.get('population_upper')))
            return dict(rows=[], scanned=1, total=1, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at=NOW.isoformat(), criteria=criteria,
                        paused=False, error='', stopped=False)
        with patch.object(tool, '_search_once', side_effect=once):
            tool.search(tool.Criteria(want=1), now=NOW, fallback_radius=None, use_cache=False)
        self.assertEqual(calls, [('至少 100 亿', None), ('至少 10 亿', 10_000_000_000),
                                 ('至少 1 亿', 1_000_000_000), ('至少 1000 万', 100_000_000),
                                 ('至少 100 万', 10_000_000)])

    def test_radius_fallback_excludes_covered_inner_circle_only(self):
        for complete in (True, False):
            calls = []
            def once(criteria, **kwargs):
                calls.append((criteria.radius, criteria.population, kwargs.get('radius_lower'),
                              kwargs.get('population_upper')))
                return dict(rows=[], scanned=0, total=0,
                            termination=Status.EXHAUSTED if complete else Status.LIMIT,
                            notes=['候选分页已取完'] if complete else ['达到翻页上限，检索未完成'],
                            fetched_at=NOW.isoformat(), criteria=criteria,
                            paused=False, error='', stopped=False)
            with self.subTest(complete=complete), patch.object(tool, '_search_once', side_effect=once):
                tool.search(tool.Criteria(radius=100, want=1), now=NOW,
                            fallback_radius=200, fallback_from_radius=100)
            self.assertEqual(calls[1][:3], (200.0, '至少 100 亿', 99.999 if complete else None))
            self.assertIsNone(calls[2][2])
            self.assertEqual(calls[2][3], 10_000_000_000 if complete else None)

    def test_radius_lower_sent_to_server(self):
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', return_value=dict(count=0, results=[])) as http:
            tool._search_once(tool.Criteria(radius=200), now=NOW, radius_lower=99.999)
        self.assertEqual(http.call_args.args[1]['filters']['distance'], {'min': 99.999, 'max': 200.0})

    def test_stream_deduplicates_across_fallback_stages(self):
        first = system(name='First', id64=1)
        second = system(name='Second', id64=2)
        calls = []
        def once(criteria, **kwargs):
            calls.append(criteria.radius)
            rows = [first] if len(calls) == 1 else [first, second]
            for row in rows:
                kwargs['on_results']([row])
            return dict(rows=rows, scanned=len(rows), total=len(rows), termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at=NOW.isoformat(), criteria=criteria, paused=False, error='', stopped=False)
        events = []
        with patch.object(tool, '_search_once', side_effect=once):
            result = tool.search(tool.Criteria(want=2), now=NOW,
                                 on_results=lambda rows: events.extend(rows))
        self.assertEqual([row['name'] for row in events], ['First', 'Second'])
        self.assertEqual([row['name'] for row in result['rows']], ['First', 'Second'])

    def test_fallback_searches_only_remaining_unique_candidates(self):
        first = system(name='First', id64=1)
        second = system(name='Second', id64=2)
        calls = []
        def once(criteria, **kwargs):
            calls.append(kwargs)
            rows = [first] if len(calls) == 1 else [second]
            return dict(rows=rows, scanned=1, total=1, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at=NOW.isoformat(), criteria=criteria, paused=False, error='', stopped=False)
        with patch.object(tool, '_search_once', side_effect=once):
            result = tool.search(tool.Criteria(want=2), now=NOW)
        self.assertEqual(calls[1]['search_want'], 1)
        self.assertEqual(calls[1]['exclude_keys'], {tool._system_key(first)})
        self.assertEqual([row['name'] for row in result['rows']], ['First', 'Second'])

    def test_previously_returned_candidate_does_not_consume_stage_limit(self):
        first = system(name='First', id64=1)
        second = system(name='Second', id64=2)
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', return_value=dict(count=2, results=[first, second])):
            result = tool._search_once(tool.Criteria(want=2), now=NOW, search_want=1,
                                       exclude_keys={tool._system_key(first)})
        self.assertEqual([row['name'] for row in result['rows']], ['Second'])

    def test_population_band_disabled_after_incomplete_or_capped_scan(self):
        for note, total in [('达到翻页上限，检索未完成', 100), ('候选分页已取完', 10000)]:
            calls = []
            def once(criteria, **kwargs):
                calls.append(kwargs.get('population_upper'))
                return dict(rows=[], scanned=1, total=total, notes=[note],
                            fetched_at=NOW.isoformat(), criteria=criteria,
                            paused=False, error='', stopped=False)
            with self.subTest(note=note, total=total), patch.object(tool, '_search_once', side_effect=once):
                tool.search(tool.Criteria(want=1), now=NOW, fallback_radius=None, use_cache=False)
                self.assertEqual(calls, [None] * 5)

    def test_population_band_excludes_upper_boundary_locally(self):
        rows = [system(name='Upper', id64=1, population=1_000_000_000),
                system(name='Below', id64=2, population=999_999_999),
                system(name='Lower', id64=3, population=100_000_000)]
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', return_value=dict(count=3, results=rows)) as http:
            result = tool._search_once(tool.Criteria(population='至少 1 亿'), now=NOW,
                                       population_upper=1_000_000_000)
        self.assertEqual([row['name'] for row in result['rows']], ['Below', 'Lower'])
        self.assertEqual(http.call_args.args[1]['filters']['population']['value'],
                         [100_000_000, 1_000_000_000])
        self.assertTrue(http.call_args.kwargs['compressed'])

    def test_radius_fallback_stops_before_population_relaxation(self):
        rich = system(name='Rich', id64=1, population=20_000_000_000)
        wide = system(name='Wide Rich', id64=2, x=80, population=10_000_000_000)
        responses = [dict(count=1, results=[rich]),
                     dict(count=2, results=[rich, wide])]
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json',
                             side_effect=lambda *a, **k: copy.deepcopy(responses.pop(0))):
            result = tool.search(tool.Criteria(want=2), now=NOW)
        self.assertEqual([row['name'] for row in result['rows']], ['Rich', 'Wide Rich'])
        self.assertEqual(result['criteria'].radius, 100.0)
        self.assertEqual(result['criteria'].population, '至少 100 亿')
        self.assertEqual(len(result['fallback']['stages']), 1)
        self.assertIn('50 ly 内结果不足，已扩大到 100 ly', result['notes'])
        self.assertNotIn('100 ly 内人口至少 100 亿的结果不足，已回退到至少 100 万',
                         result['notes'])

    def test_no_fallback_when_enough_results_or_disabled(self):
        response = dict(count=1, results=[system()])
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', return_value=copy.deepcopy(response)) as http:
            enough = tool.search(tool.Criteria(want=1), now=NOW)
        self.assertEqual(len(enough['rows']), 1)
        self.assertNotIn('fallback', enough)
        self.assertEqual(http.call_count, 1)
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', return_value=copy.deepcopy(response)) as http:
            disabled = tool.search(tool.Criteria(want=2), fallback_radius=None,
                                   fallback_population=None, now=NOW)
        self.assertEqual(len(disabled['rows']), 1)
        self.assertNotIn('fallback', disabled)
        self.assertEqual(http.call_count, 1)

    def test_custom_radius_is_not_auto_expanded(self):
        response = dict(count=1, results=[system()])
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', return_value=copy.deepcopy(response)) as http:
            result = tool.search(tool.Criteria(radius=20, want=2),
                                 fallback_population=None, now=NOW)
        self.assertEqual(len(result['rows']), 1)
        self.assertNotIn('fallback', result)
        self.assertEqual(http.call_count, 1)
        self.assertEqual(http.call_args.args[1]['filters']['distance']['max'], 20.0)

    def test_validation_before_network(self):
        with patch.object(eng, 'search') as search:
            for changes in (dict(reference=''), dict(radius=0), dict(radius=float('nan')),
                            dict(material='unknown'), dict(population='bad'), dict(freshness='bad'),
                            dict(want=0), dict(want=True), dict(max_pages=-1),
                            dict(require_manufactured_trader='yes')):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    tool.search(tool.Criteria(**changes))
            with self.assertRaises(ValueError):
                tool.search(tool.Criteria(), fallback_radius=0)
            with self.assertRaises(ValueError):
                tool.search(tool.Criteria(), fallback_population='bad')
            search.assert_not_called()

    def test_optional_manufactured_trader_checks_same_system_before_limit(self):
        systems = [system('Empire', name='Not HGE', id64=10), system(name='No trader', id64=11),
                   system(name='Target', id64=12), system(name='Unneeded', id64=13)]
        calls = []
        def http(url, payload, **kwargs):
            calls.append((url, payload))
            if url.endswith('/systems/search'):
                return dict(count=4, results=copy.deepcopy(systems))
            name = payload['filters']['system_name']['value'][0]
            self.assertEqual(payload['filters']['material_trader']['value'], ['Manufactured'])
            if name == 'No trader':
                return dict(results=[dict(name='Raw trader', system_name=name, material_trader='Raw'),
                                     dict(name='Encoded trader', system_name=name, material_trader='Encoded'),
                                     dict(name='Unknown', system_name=name),
                                     dict(name='Neighbour', system_name='Other', material_trader='Manufactured')])
            self.assertEqual(name, 'Target')
            return dict(results=[dict(name='Trade Port', system_name=name, system_id64=12,
                                       material_trader='Manufactured', updated_at=NOW.isoformat())])
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', side_effect=http):
            result = tool.search(tool.Criteria(want=1, require_manufactured_trader=True), now=NOW)
        self.assertEqual([r['name'] for r in result['rows']], ['Target'])
        self.assertEqual(result['rows'][0]['_hge']['manufactured_trader']['name'], 'Trade Port')
        self.assertEqual(len(calls), 3)
        # Disabled is backward-compatible and must not make station requests.
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', return_value=dict(results=[system()], count=1)) as http:
            result = tool.search(tool.Criteria(want=1), now=NOW)
        self.assertEqual(len(result['rows']), 1)
        self.assertEqual(http.call_count, 1)

    def test_trader_pagination_identity_unknown_and_cancellation(self):
        row = system()
        wrong = dict(id=1, name='Wrong identity', system_name='Candidate', system_id64=999,
                     material_trader='Manufactured')
        good = dict(id=2, name='Trade Port', system_name='Candidate', system_id64=1,
                    material_trader='Manufactured')
        with patch.object(eng, '_http_json', side_effect=[dict(results=[wrong]), dict(results=[good])]) as http:
            result = tool.find_manufactured_trader(row, page_size=1)
        self.assertEqual(result['name'], 'Trade Port')
        self.assertEqual(http.call_count, 2)
        for response in (dict(results='bad'), dict(results=[wrong])):
            with patch.object(eng, '_http_json', return_value=response), self.assertRaises(ValueError):
                tool.find_manufactured_trader(row, page_size=1, max_pages=1)
        with patch.object(eng, '_http_json', return_value=dict(results=[wrong])), self.assertRaises(ValueError):
            tool.find_manufactured_trader(row, page_size=1, max_pages=3)
        stop = threading.Event()
        def stopped(*args, **kwargs):
            stop.set()
            return dict(results=[good])
        with patch.object(eng, '_http_json', side_effect=stopped), self.assertRaises(InterruptedError):
            tool.find_manufactured_trader(row, stop=stop)

    def test_trader_failure_retains_verified_rows_and_incomplete_evidence_is_not_a_hit(self):
        rows = [system(name='First', id64=1), system(name='Second', id64=2)]
        good = dict(name='Trade Port', system_name='First', material_trader='Manufactured')
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', side_effect=[dict(results=rows, count=2), dict(results=[good]), URLError('offline')]):
            result = tool.search(tool.Criteria(want=2, require_manufactured_trader=True), now=NOW)
        self.assertEqual([r['name'] for r in result['rows']], ['First'])
        self.assertTrue(result['paused'])
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', side_effect=[dict(results=[system()], count=1), dict(results='bad')]):
            result = tool.search(tool.Criteria(require_manufactured_trader=True),
                                 fallback_radius=None, fallback_population=None, now=NOW)
        self.assertEqual(result['rows'], [])
        self.assertIn('部分候选的人造材料商人资料无法核实，未计入结果', result['notes'])

    def test_real_engine_rejects_before_limit_and_requeries_every_run(self):
        response = dict(count=3, results=[system('Empire', 'Election', id64=2, name='Wrong'),
                                           system(name='Good'), system(id64=3, name='Duplicate')])
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', side_effect=lambda *a, **k: copy.deepcopy(response)) as http:
            result = tool.search(tool.Criteria(want=1), now=NOW)
            again = tool.search(tool.Criteria(want=1), now=NOW)
        self.assertEqual([r['name'] for r in result['rows']], ['Good'])
        self.assertEqual(http.call_count, 2)
        self.assertTrue(http.call_args.kwargs['compressed'])
        self.assertEqual(again['rows'][0]['_hge']['controller'], 'Controller')
        filters = http.call_args.args[1]['filters']
        self.assertIn('population', filters)
        self.assertEqual(filters['updated_at']['value'],
                         [(NOW - timedelta(hours=48)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                          (NOW + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')])
        self.assertEqual(filters['allegiance'], {'value': ['Federation']})
        self.assertNotIn('controlling_minor_faction_state', filters)
        self.assertNotIn('minor_faction_presences', filters)
        self.assertNotIn('_hge', response['results'][1])

    def test_unlimited_freshness_does_not_filter_server_timestamp(self):
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', return_value=dict(count=0, results=[])) as http:
            tool._search_once(tool.Criteria(freshness='不限'), now=NOW)
        self.assertNotIn('updated_at', http.call_args.args[1]['filters'])

    def test_system_allegiance_prefilter_retains_controller_verification(self):
        for material, expected in [('improvised', ['Alliance', 'Independent']),
                                   ('all', ['Alliance', 'Empire', 'Federation', 'Independent'])]:
            with self.subTest(material=material), \
                    patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                    patch.object(eng, '_http_json', return_value=dict(count=0, results=[])) as http:
                tool._search_once(tool.Criteria(material=material), now=NOW)
                filters = http.call_args.args[1]['filters']
                self.assertEqual(filters['allegiance'], {'value': expected})
                self.assertNotIn('minor_faction_presences', filters)
                self.assertNotIn('controlling_minor_faction_state', filters)

    def test_trace_reports_stage_and_network_request_without_changing_hits(self):
        events = []
        row = system(name='Good')
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', return_value=dict(count=1, results=[row])):
            result = tool.search(tool.Criteria(want=1), now=NOW,
                                 trace=lambda event, **details: events.append((event, details)))
        self.assertEqual([name for name, _ in events],
                         ['stage_start', 'request_start', 'request_finish', 'stage_finish'])
        self.assertEqual(events[2][1]['rows'], 1)
        self.assertEqual(events[3][1]['hits'], 1)
        self.assertEqual(result['rows'][0]['name'], 'Good')

    def test_deadline_during_request_processes_received_page_without_fetching_next(self):
        stop = threading.Event()
        rows = [system(name=f'Candidate {i}', id64=i + 1) for i in range(500)]

        def fetch(*args, **kwargs):
            stop.set()
            return dict(count=501, results=rows)

        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', side_effect=fetch) as http:
            result = tool.search(tool.Criteria(want=2), stop=stop, now=NOW)
        self.assertEqual([row['name'] for row in result['rows']], ['Candidate 0', 'Candidate 1'])
        self.assertTrue(result['stopped'])
        self.assertEqual(http.call_count, 1)
        self.assertNotIn('fallback', result)

    def test_deadline_does_not_start_material_trader_checks(self):
        stop = threading.Event()
        def fetch(*args, **kwargs):
            stop.set()
            return dict(count=1, results=[system(name='Candidate')])
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                patch.object(eng, '_http_json', side_effect=fetch), \
                patch.object(tool, 'find_manufactured_trader') as trader:
            result = tool.search(tool.Criteria(want=1, require_manufactured_trader=True),
                                 stop=stop, now=NOW)
        self.assertTrue(result['stopped'])
        self.assertEqual(result['rows'], [])
        trader.assert_not_called()

    def test_network_error_and_stop_retain_only_verified_results(self):
        rows = [system(id64=i, name=f'Candidate {i}', state='Election' if i == 0 else 'Boom') for i in range(500)]
        with patch.object(eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), 0)), \
                patch.object(eng, '_http_json', side_effect=[dict(count=501, results=rows), URLError('offline')]):
            result = tool.search(tool.Criteria(want=2), now=NOW)
        self.assertEqual([r['name'] for r in result['rows']], ['Candidate 0'])
        self.assertTrue(result['paused'])
        self.assertIn('offline', result['error'])
        stop = threading.Event()
        stop.set()
        with patch.object(eng, '_http_json') as http:
            result = tool.search(tool.Criteria(), stop=stop, now=NOW)
            self.assertTrue(result['stopped'])
            self.assertEqual(result['rows'], [])
            http.assert_not_called()

    def test_fallback_error_is_surfaced_on_combined_result(self):
        with patch.object(tool, '_search_once', side_effect=[
            dict(rows=[], total=0, scanned=0, complete=True, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                 stopped=False, paused=False, error=None),
            RuntimeError('fallback boom'),
        ]):
            result = tool.search(tool.Criteria(want=2), fallback_radius=200, fallback_population=None, now=NOW)
        self.assertEqual(result['error'], 'fallback boom')
