"""Tests for the headless agent CLI: protocol, adapters, and process entry."""
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
from search_status import Status, finish
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src', 'agent_tools'))
import agent_cli
import agent_tool
from agent_tools import handlers

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')


def request(operation, arguments=None, **extra):
    return dict(interface_version='1', operation=operation,
                arguments=arguments or {}, **extra)


def run(operation, arguments=None, **extra):
    return agent_cli.run_request(request(operation, arguments, **extra))


def fake_search(kind, conditions, *, want, max_pages, stop=None,
                corrections=None, notes=None, **kwargs):
    if corrections is not None:
        corrections.append(('Sol', 'Sol'))
    if notes is not None:
        finish(notes, Status.EXHAUSTED)
    rows = [dict(name=f'System {i}', population=1000 + i, distance=10.0 + i,
                 nan_field=math.nan) for i in range(want + 3)]
    return rows, 500, 42


class ProtocolTests(unittest.TestCase):
    def test_compressed_candidate_reuse_expiry_and_bypass(self):
        import gzip
        from io import BytesIO
        import search_page_cache

        def download(request, **kwargs):
            row = dict(name='A', id64=17, x=1, y=0, z=0, stations=[dict(name='Base')])
            stream = BytesIO(gzip.compress(json.dumps(dict(count=1, results=[row])).encode()))
            stream.headers = {'Content-Encoding': 'gzip'}
            return stream

        args = dict(conditions=[dict(type='distance', ref_system='Sol', max_ly=10)])
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(search_page_cache, 'cache_directory', return_value=folder), \
             patch.object(handlers.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch('request_control.request', side_effect=lambda url, op: op()), \
             patch('urllib.request.urlopen', side_effect=download) as http, \
             patch('search_page_cache.time.time', return_value=100) as clock:
            first = run('search_systems', args, output='compact')
            self.assertNotIn('stations', first['results'][0])
            clock.return_value = 105
            second = run('search_systems', args)
            self.assertEqual(second['results'][0]['stations'][0]['name'], 'Base')
            self.assertEqual(second['coverage']['page_reuse']['hits'], 1)
            self.assertEqual(http.call_count, 1)
            run('search_systems', args, limits={'reuse_seconds': 0})
            self.assertEqual(http.call_count, 2)
            clock.return_value = 130
            run('search_systems', args)
            self.assertEqual(http.call_count, 3)
            run('search_systems', dict(args, page_size=100))
            self.assertEqual(http.call_count, 4)
            self.assertIsNone(search_page_cache.current.get())

    def test_live_hge_and_full_outfitting_never_use_candidate_cache(self):
        import search_page_cache

        def check(args):
            self.assertIsNone(search_page_cache.current.get())
            return {}, 'ok', {'complete': True}, {}

        for name in ('search_hge', 'search_full_outfitting'):
            with self.subTest(name=name), patch.dict(agent_cli.OPERATIONS[name], run=check):
                self.assertEqual(run(name, limits={'reuse_seconds': 30})['status'], 'ok')

    def test_replaced_first_page_invalidates_old_later_pages(self):
        import gzip
        from io import BytesIO
        import search_page_cache
        from pathlib import Path

        def download(request, **kwargs):
            page = json.loads(request.data)['page']
            row = dict(name=f'S{page}', id64=page + 1, x=1, y=0, z=0)
            stream = BytesIO(gzip.compress(json.dumps(dict(count=2, results=[row])).encode()))
            stream.headers = {'Content-Encoding': 'gzip'}
            return stream

        args = dict(page_size=1, want=2, conditions=[dict(type='distance', ref_system='Sol', max_ly=10)])
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(search_page_cache, 'cache_directory', return_value=folder), \
             patch.object(handlers.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch('request_control.request', side_effect=lambda url, op: op()), \
             patch('urllib.request.urlopen', side_effect=download) as http, \
             patch('search_page_cache.time.time', return_value=100) as clock:
            run('search_systems', dict(args, want=1))
            first = next(Path(folder).rglob('*.gzpage'))
            run('search_systems', args)
            self.assertEqual(run('search_systems', args)['coverage']['page_reuse']['hits'], 2)
            self.assertEqual(http.call_count, 2)
            first.write_bytes(b'corrupt')
            clock.return_value = 105
            response = run('search_systems', args)
            self.assertEqual(response['coverage']['page_reuse']['hits'], 0)
            self.assertEqual(http.call_count, 4)

    def test_small_cli_search_stops_early_and_respects_fixed_paging(self):
        calls = []

        def fetch(url, payload, **kwargs):
            size = payload['size']
            calls.append((payload['page'], size))
            return {'count': 2000, 'results': [
                dict(id64=i + 1, name=f'S{i}', x=1, y=0, z=0) for i in range(size)]}

        args = dict(want=5, conditions=[dict(type='distance', ref_system='Sol', max_ly=10)])
        with patch.object(handlers.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(handlers.eng, '_http_json', side_effect=fetch):
            for options in ({}, {'page_size': 33}, {'max_pages': 1}):
                response = run('search_systems', dict(args, **options))
                self.assertEqual(response['status'], 'ok')
                self.assertEqual(len(response['results']), 5)
        self.assertEqual(calls, [(0, 500), (0, 33), (0, 500)])

    def test_fixed_pages_do_not_skip_or_repeat_offsets_after_local_rejections(self):
        for want in (5, 100, 200):
            offsets = []
            pages = []

            def fetch(url, payload, **kwargs):
                size = payload['size']
                start = payload['page'] * size
                pages.append((payload['page'], size))
                indexes = range(start, start + size)
                offsets.extend(indexes)
                return {'count': 2000, 'results': [
                    dict(id64=i + 1, name=f'S{i}', x=20 if i < 501 else 1, y=0, z=0)
                    for i in indexes]}

            args = dict(want=want, conditions=[dict(type='distance', ref_system='Sol', max_ly=10)])
            with self.subTest(want=want), \
                 patch.object(handlers.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                 patch.object(handlers.eng, '_http_json', side_effect=fetch):
                response = run('search_systems', args)
                self.assertEqual(offsets, list(range(1000)))
                self.assertEqual(pages, [(0, 500), (1, 500)])
                self.assertEqual(response['results'][0]['name'], 'S501')
                self.assertEqual(len(response['results']), want)

    def test_repeated_page_and_target_are_independent_of_note_text(self):
        from search_status import MESSAGES
        row = dict(name='Example', id64=17, x=1, y=0, z=0, stations=[{'name': 'Port'}])
        args = dict(page_size=1, conditions=[dict(type='distance', ref_system='Sol', max_ly=10)])
        with patch.object(handlers.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(handlers.eng, '_http_json', return_value={'count': 20, 'results': [row]}), \
             patch.dict(MESSAGES, {Status.DUPLICATE: '候选分页已取完', Status.TARGET: 'changed'}):
            partial = run('search_systems', args, output='compact')
            success = run('search_systems', dict(args, want=1))
            projected = run('search_systems', dict(args, want=1), output='compact',
                            limits={'fields': ['stations']})
        self.assertEqual(partial['status'], 'partial')
        self.assertEqual(partial['coverage']['termination'], 'duplicate_page')
        self.assertNotIn('stations', partial['results'][0])
        self.assertEqual(success['status'], 'ok')
        self.assertTrue(success['coverage']['target_reached'])
        self.assertFalse(success['coverage']['pages_exhausted'])
        self.assertEqual(success['results'][0]['stations'], row['stations'])
        self.assertEqual(projected['results'], [{'stations': row['stations']}])

    def test_output_validation_and_upstream_json_error(self):
        self.assertEqual(run('capabilities', output='invalid')['error']['code'], 'invalid_request')
        with patch.object(handlers.eng, 'resolve_ref', side_effect=json.JSONDecodeError('bad', '', 0)):
            response = run('resolve_system', {'name': 'Sol'})
        self.assertEqual(response['error']['code'], 'operation_failed')

    def test_hge_stream_projects_and_limits_candidates(self):
        observed = []
        def fake_search(criteria, **kwargs):
            rows = [{'name': 'First', 'population': 7}, {'name': 'Second', 'population': 8}]
            for row in rows:
                kwargs['on_results']([row])
            return dict(rows=rows, termination=Status.TARGET, notes=['已达到所需结果数，返回首批命中'], scanned=2,
                        total=2, criteria=criteria, stopped=False, paused=False, error='')
        with patch.object(handlers.hge_tool, 'search', side_effect=fake_search):
            result = agent_cli.run_request(
                request('search_hge', {'reference': 'Sol'},
                        limits={'fields': ['name'], 'return_rows': 1}),
                candidate_callback=observed.append)
        self.assertEqual(observed, [{'name': 'First'}])
        self.assertEqual(result['results'], [{'name': 'First'}])

    def test_stream_hge_json_lines_and_normal_protocol(self):
        request_data = request('search_hge', {'reference': 'Sol'}, request_id='sample')
        def fake_run(data, progress=None, candidate_callback=None):
            if candidate_callback:
                candidate_callback({'name': 'First'})
            return {'operation': 'search_hge', 'status': 'ok', 'results': [{'name': 'First'}]}
        for flag in (True, False):
            out = StringIO()
            with self.subTest(stream=flag), patch.object(sys, 'stdin', StringIO(json.dumps(request_data))), \
                    patch.object(agent_cli, 'run_request', side_effect=fake_run), \
                    patch.object(agent_cli, 'log_call'), redirect_stdout(out):
                self.assertEqual(agent_cli.main(['--stream-hge'] if flag else []), 0)
            lines = [json.loads(line) for line in out.getvalue().splitlines()]
            if flag:
                self.assertEqual([line['event'] for line in lines], ['candidate', 'final'])
                self.assertEqual(lines[0]['request_id'], 'sample')
                self.assertEqual(lines[1]['response']['status'], 'ok')
            else:
                self.assertEqual(len(lines), 1)
                self.assertEqual(lines[0]['status'], 'ok')

    def test_capabilities_lists_operations_and_limits(self):
        response = run('capabilities')
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['interface_version'], '1')
        self.assertEqual(response['application_version'], agent_cli.app_metadata.PROJECT_VERSION)
        names = [item['name'] for item in response['operations']]
        self.assertEqual(len(names), 20)
        self.assertIn('search_carrier_parking', names)
        self.assertIn('search_technology_brokers', names)
        self.assertIn('search_material_traders', names)
        self.assertIn('refresh_material_traders', names)
        self.assertEqual(names, sorted(names))
        self.assertIn('read_current_system', names)
        offline = {item['name'] for item in response['operations'] if not item['network']}
        self.assertIn('capabilities', offline)
        self.assertIn('read_current_system', offline)
        self.assertNotIn('search_pve', offline)
        self.assertEqual(response['limits']['max_return_rows'], 10000)

    def test_describe_returns_schema(self):
        response = run('describe', dict(operation='search_pve'))
        self.assertEqual(response['status'], 'ok')
        self.assertTrue(response['arguments']['reference']['required'])
        self.assertFalse(response['arguments']['prefer_low']['required'])

    def test_describe_unknown_operation(self):
        response = run('describe', dict(operation='nope'))
        self.assertEqual(response['status'], 'error')
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertIn('capabilities', response['error']['message'])

    def test_interface_version_must_match(self):
        response = agent_cli.run_request(dict(interface_version='2', operation='capabilities'))
        self.assertEqual(response['error']['code'], 'invalid_request')

    def test_request_must_be_object(self):
        response = agent_cli.run_request([1, 2])
        self.assertEqual(response['error']['code'], 'invalid_request')

    def test_options_lists_groups_and_values(self):
        response = run('options')
        self.assertEqual(response['status'], 'ok')
        self.assertIn('rare_goods_sources', response['groups'])
        self.assertIn('engineer_module_specs', response['groups'])
        one = run('options', dict(group='powerplay_powers'))
        self.assertIn('A. Lavigny-Duval', one['values'])
        self.assertGreaterEqual(len(one['values']), 12)

    def test_options_unknown_group_is_invalid_request(self):
        response = run('options', dict(group='nope'))
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertIn('rare_goods_sources', response['error']['message'])

    def test_invalid_limits_do_not_reach_the_search(self):
        for limits in (dict(return_rows=0), dict(return_rows='all'),
                       dict(deadline_seconds=0), dict(deadline_seconds=90000),
                       dict(fields=[]), dict(fields=['name', 3])):
            with self.subTest(limits=limits), \
                    patch('agent_tools.handlers.eng.search') as never:
                response = agent_cli.run_request(
                    request('search_systems', dict(conditions=[dict(type='distance',
                                                                    ref_system='Sol', max_ly=10)]),
                            limits=limits))
                self.assertEqual(response['status'], 'error', limits)
                self.assertEqual(response['error']['code'], 'invalid_request', limits)
                never.assert_not_called()

    def test_generic_search_projects_fields_and_truncates(self):
        with patch('agent_tools.handlers.eng.normalize_conditions', lambda kind, c: c), \
                patch('agent_tools.handlers.eng.search', fake_search):
            response = run('search_systems',
                           dict(conditions=[dict(type='distance', ref_system='Sol', max_ly=10)]),
                           limits=dict(return_rows=3, fields=['name', 'distance']))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(len(response['results']), 3)
        self.assertEqual(response['results'][0], dict(name='System 0', distance=10.0))
        self.assertTrue(response['coverage']['truncated'])
        self.assertEqual(response['coverage']['server_count'], 500)
        self.assertEqual(response['coverage']['scanned'], 42)
        self.assertTrue(response['coverage']['complete'])
        self.assertEqual(response['kind'], 'systems')

    def test_carrier_parking_real_engine_counts_filters_and_limits(self):
        records = [
            dict(name='Near', id64=1, x=1, y=0, z=0, needs_permit=False,
                 stations=[dict(type='Drake-Class Carrier'), dict(type='Settlement')]),
            dict(name='Unknown', id64=2, x=2, y=0, z=0, needs_permit=False, stations=[{}]),
            dict(name='Permit', id64=3, x=3, y=0, z=0, needs_permit=True, stations=[]),
        ]
        with patch.object(handlers.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(handlers.eng, '_http_json', return_value={'count': 3, 'results': records}):
            response = run('search_carrier_parking', {'reference': 'Sol'},
                           limits={'return_rows': 1, 'fields': ['name', '_carrier_count']})
            bounded = run('search_carrier_parking',
                          {'reference': 'Sol', 'min_carriers': 1, 'max_carriers': 1})
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['radius'], 30)
        self.assertEqual(response['results'], [{'name': 'Near', '_carrier_count': 1}])
        self.assertEqual(response['coverage']['unknown'], 1)
        self.assertEqual(response['coverage']['matched'], 2)
        self.assertTrue(response['coverage']['truncated'])
        self.assertEqual([row['name'] for row in bounded['results']], ['Near'])
        self.assertIn('not live', ' '.join(response['notes']))

    def test_carrier_parking_input_and_incomplete_status(self):
        for args in ({}, {'reference': None}, {'reference': 'Sol', 'radius': 51},
                     {'reference': 'Sol', 'radius': '30'}, {'reference': 'Sol', 'exclude_permit': 'false'},
                     {'reference': 'Sol', 'min_carriers': -1},
                     {'reference': 'Sol', 'min_carriers': 2, 'max_carriers': 1}):
            with self.subTest(args=args), patch.object(handlers.eng, '_http_json') as http:
                response = run('search_carrier_parking', args)
                self.assertEqual(response['error']['code'], 'invalid_request')
                http.assert_not_called()
        info = dict(reference='Sol', radius=30, scanned=500, total=10000,
                    complete=False, unknown=1, notes=['page limit'], corrections=[])
        with patch.object(handlers.eng, 'carrier_parking_search', return_value=(info, [])):
            response = run('search_carrier_parking', {'reference': 'Sol'})
        self.assertEqual(response['status'], 'partial')
        self.assertFalse(response['coverage']['complete'])

    def test_carrier_parking_cancelled_retains_results(self):
        def stopped(reference, **kwargs):
            kwargs['stop'].set()
            return (dict(reference=reference, radius=30, scanned=1, total=2, complete=False,
                         unknown=0, notes=[], corrections=[]), [{'name': 'A', '_carrier_count': 0}])
        with patch.object(handlers.eng, 'carrier_parking_search', side_effect=stopped):
            response = run('search_carrier_parking', {'reference': 'Sol'})
        self.assertEqual(response['status'], 'cancelled')
        self.assertEqual(response['results'][0]['name'], 'A')
        self.assertFalse(response['coverage']['complete'])

    def test_material_traders_project_fields_and_truncate(self):
        rows = [dict(name=kind + ' Port', material_trader=kind, distance=index)
                for index, kind in enumerate(('Raw', 'Manufactured', 'Encoded'))]
        snapshot = dict(saved=3)
        data = dict(reference='Sol', corrected=False, rows=rows, metadata=snapshot)
        with patch.object(handlers.material_traders, 'search', return_value=data) as search:
            response = run('search_material_traders', dict(reference='Sol'),
                           limits=dict(return_rows=1, fields=['name', 'missing']))
        search.assert_called_once_with('Sol', 200)
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['results'], [dict(name='Raw Port', missing=None)])
        self.assertEqual(response['coverage']['returned'], 1)
        self.assertTrue(response['coverage']['truncated'])
        self.assertTrue(response['coverage']['complete'])
        self.assertEqual(response['coverage']['snapshot'], snapshot)
        self.assertEqual(len(data['rows']), 3)
        self.assertIn('material_trader', data['rows'][0])

    def test_material_traders_without_truncation(self):
        rows = [dict(name=kind + ' Port', material_trader=kind)
                for kind in ('Raw', 'Manufactured', 'Encoded')]
        for source_rows in (rows, []):
            with self.subTest(rows=len(source_rows)), \
                    patch.object(handlers.material_traders, 'search', return_value=dict(
                        reference='Sol', corrected=False, rows=source_rows, metadata={})):
                response = run('search_material_traders', dict(reference='Sol'),
                               limits=dict(return_rows=3))
            self.assertEqual(response['status'], 'ok')
            self.assertEqual(response['results'], source_rows)
            self.assertEqual(response['coverage']['returned'], len(source_rows))
            self.assertFalse(response['coverage']['truncated'])

    def test_generic_search_reports_partial_on_page_limit(self):
        def partial_search(kind, conditions, *, notes=None, **kwargs):
            finish(notes, Status.LIMIT)
            return [], 0, 0

        with patch('agent_tools.handlers.eng.normalize_conditions', lambda kind, c: c), \
                patch('agent_tools.handlers.eng.search', partial_search):
            response = run('search_stations',
                           dict(conditions=[dict(type='distance', ref_system='Sol', max_ly=10)]))
        self.assertEqual(response['status'], 'partial')
        self.assertFalse(response['coverage']['complete'])

    def test_generic_search_reports_cancelled_on_stop(self):
        def stopped_search(kind, conditions, *, stop=None, notes=None, **kwargs):
            stop.set()
            finish(notes, Status.CANCELLED)
            return [], 0, 0

        with patch('agent_tools.handlers.eng.normalize_conditions', lambda kind, c: c), \
                patch('agent_tools.handlers.eng.search', stopped_search):
            response = run('search_stations',
                           dict(conditions=[dict(type='distance', ref_system='Sol', max_ly=10)]))
        self.assertEqual(response['status'], 'cancelled')
        self.assertIn('verified hits', response['coverage']['reason'])

    def test_non_finite_floats_are_nulled(self):
        with patch('agent_tools.handlers.eng.normalize_conditions', lambda kind, c: c), \
                patch('agent_tools.handlers.eng.search', fake_search):
            response = run('search_systems',
                           dict(conditions=[dict(type='distance', ref_system='Sol', max_ly=10)]),
                           limits=dict(return_rows=1))
        self.assertIsNone(response['results'][0]['nan_field'])
        json.dumps(response, allow_nan=False)  # must not raise

    def test_invalid_conditions_are_invalid_requests(self):
        for arguments in (dict(), dict(conditions=[]), dict(conditions='distance')):
            with self.subTest(arguments=arguments), \
                    patch('agent_tools.handlers.eng.search') as never:
                response = run('search_systems', arguments)
                self.assertEqual(response['error']['code'], 'invalid_request')
                never.assert_not_called()

    def test_deadline_cancels_a_slow_operation(self):
        def slow_read(directory):
            deadline.event.wait(5)
            raise InterruptedError

        deadline = threading.Event()
        started = threading.Event()

        def gated_read(directory):
            started.set()
            deadline.wait(5)
            raise InterruptedError

        def on_timer():
            started.wait(5)
            deadline.set()

        with patch('agent_tools.handlers.journal_location.read_current_system', gated_read), \
                patch('agent_tools.handlers.journal_location.default_directory', lambda: 'nowhere'):
            timer = threading.Timer(0.2, on_timer)
            timer.start()
            try:
                response = run('read_current_system', limits=dict(deadline_seconds=0.1))
            finally:
                timer.cancel()
                deadline.set()
        self.assertEqual(response['status'], 'cancelled')
        self.assertFalse(response['coverage']['complete'])
        self.assertIn('request_id', response)

    def test_network_failure_is_retryable_operation_failed(self):
        import urllib.error
        with patch('agent_tools.handlers.eng.resolve_ref',
                   lambda name: (_ for _ in ()).throw(urllib.error.URLError('down'))):
            response = run('resolve_system', dict(name='Sol'))
        self.assertEqual(response['status'], 'error')
        self.assertEqual(response['error']['code'], 'operation_failed')
        self.assertTrue(response['error']['retryable'])
        self.assertEqual(response['error']['exception_type'], 'URLError')

    def test_resolve_system_returns_coordinates(self):
        with patch('agent_tools.handlers.eng.resolve_ref', lambda name: ('Sol', (0.0, 1.0, 2.0), True)):
            response = run('resolve_system', dict(name='sol'))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['system'], 'Sol')
        self.assertEqual(response['coords'], dict(x=0.0, y=1.0, z=2.0))
        self.assertTrue(response['corrected'])
        self.assertIn('warnings', response)

    def test_read_current_system_reports_journal_evidence(self):
        location = SimpleNamespace(system='Sol', timestamp='2026-11-10T17:33:11Z',
                                   filename='Journal.01.log')
        with patch('agent_tools.handlers.journal_location.read_current_system',
                   side_effect=lambda directory: location) as reader:
            response = run('read_current_system', dict(directory='D:/Games'))
        reader.assert_called_once_with('D:/Games')
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['system'], 'Sol')
        self.assertEqual(response['source'], 'Elite Dangerous Journal')


class SearchAdapterTests(unittest.TestCase):
    def search(self, arguments, **extra):
        with patch('agent_tools.handlers.eng.normalize_conditions', lambda kind, c: c), \
                patch('agent_tools.handlers.eng.search', fake_search):
            return run('search_systems', arguments, **extra)

    def test_conditions_echoed_in_response(self):
        conditions = [dict(type='distance', ref_system='Sol', min_ly=None, max_ly=10, mode='inside')]
        response = self.search(dict(conditions=conditions))
        self.assertEqual(response['conditions'], conditions)

    def test_notes_and_corrections_surfaced(self):
        response = self.search(dict(conditions=[dict(type='distance', ref_system='Sol', max_ly=10)]))
        self.assertIn('候选分页已取完', response['notes'])


class ToolAdapterTests(unittest.TestCase):
    def test_pve_cli_defaults_and_explicit_overrides(self):
        info = dict(complete=True, scanned=0, mode='missions', notes=[], errors=[])
        seen = []
        def search(criteria, stop=None):
            seen.append(criteria)
            return info, []
        with patch('agent_tools.handlers.pve_tool.search', side_effect=search):
            default = run('search_pve', dict(reference='Sol'))
            explicit = run('search_pve', dict(reference='Sol', radius=0, min_factions=0,
                                               min_federation=2, min_empire=1))
        self.assertEqual(default['status'], 'ok')
        self.assertEqual((seen[0].radius, seen[0].min_factions,
                          seen[0].min_federation, seen[0].min_empire), (100, 5, 0, 0))
        self.assertEqual((seen[1].radius, seen[1].min_factions,
                          seen[1].min_federation, seen[1].min_empire), (0, 0, 2, 1))
        self.assertEqual(default['criteria']['radius'], 100)
        self.assertEqual(default['criteria']['min_factions'], 5)
        self.assertEqual(explicit['criteria']['radius'], 0)

    def test_pve_complete_scan(self):
        info = dict(complete=True, scanned=7, mode='missions', confirmed_res=3,
                    inferred_res=1, hits=2, notes=['ok'], errors=[])
        with patch('agent_tools.handlers.pve_tool.search', lambda criteria, stop=None: (info, [dict(source='A', site_evidence='res')])):
            response = run('search_pve', dict(reference='Sol', radius=30))
        self.assertEqual(response['status'], 'ok')
        self.assertTrue(response['coverage']['complete'])
        self.assertEqual(response['coverage']['confirmed_res'], 3)
        self.assertEqual(response['results'], [dict(source='A', site_evidence='res')])
        self.assertEqual(response['criteria']['reference'], 'Sol')

    def test_pve_defaults_exclude_unknown_and_cnb(self):
        rows = [dict(source='A', site_evidence='res'),
                dict(source='B', site_evidence='rings'),
                dict(source='C', site_evidence='unknown'),
                dict(source='D', site_evidence='cnb')]
        captured = []
        def search(criteria, stop=None):
            captured.append(criteria)
            return dict(complete=True, scanned=4, mode='RES + Unknown', notes=[], errors=[]), rows
        with patch('agent_tools.handlers.pve_tool.search', side_effect=search):
            response = run('search_pve', dict(reference='Sol'))
        self.assertFalse(captured[0].cnb_fallback)
        self.assertEqual([row['source'] for row in response['results']], ['A', 'B'])
        self.assertEqual(response['coverage']['unknown_excluded'], 1)
        self.assertEqual(response['coverage']['hits'], 2)
        self.assertEqual(response['status'], 'partial')

    def test_pve_explicit_unknown_and_cnb_options(self):
        rows = [dict(source='C', site_evidence='unknown'), dict(source='D', site_evidence='cnb')]
        captured = []
        def search(criteria, stop=None):
            captured.append(criteria)
            return dict(complete=True, scanned=2, mode='Unknown', notes=[], errors=[]), rows
        with patch('agent_tools.handlers.pve_tool.search', side_effect=search):
            response = run('search_pve', dict(reference='Sol', include_unknown=True, cnb_fallback=True))
        self.assertTrue(captured[0].cnb_fallback)
        self.assertEqual(response['results'], rows)
        self.assertEqual(response['status'], 'ok')

    def test_pve_stopped_is_cancelled(self):
        def stopped(criteria, stop=None):
            stop.set()
            return dict(complete=False, scanned=1, mode='missions', notes=[], errors=[]), []

        with patch('agent_tools.handlers.pve_tool.search', stopped):
            response = run('search_pve', dict(reference='Sol'))
        self.assertEqual(response['status'], 'cancelled')

    def test_hge_accepts_numeric_option_bounds(self):
        tables = dict(POPULATION_OPTIONS={'不限': None, '最少1万': 10000},
                      FRESHNESS_OPTIONS={'不限': None, '近1天': 24})
        result = dict(rows=[dict(name='X')], total=1, scanned=2, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                      fetched_at='2026-11-10T00:00:00Z', paused=False, error='', stopped=False)
        captured = {}
        with patch('agent_tools.handlers.hge_tool.POPULATION_OPTIONS', tables['POPULATION_OPTIONS']), \
                patch('agent_tools.handlers.hge_tool.FRESHNESS_OPTIONS', tables['FRESHNESS_OPTIONS']), \
                patch('agent_tools.handlers.hge_tool.search',
                      lambda criteria, stop=None, **kwargs: captured.update(criteria=criteria) or result):
            response = run('search_hge', dict(reference='Sol', radius=50,
                                              population=10000, freshness=24))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(captured['criteria'].population, '最少1万')
        self.assertEqual(captured['criteria'].freshness, '近1天')

    def test_hge_defaults_and_reports_fallback_ladder(self):
        requested = {}
        result = dict(rows=[], total=0, scanned=0,
                      termination=Status.EXHAUSTED, notes=['50 ly 内结果不足，已扩大到 100 ly',
                             '100 ly 内人口至少 1000 万的结果不足，已回退到至少 100 万',
                             '候选分页已取完'],
                      fetched_at='2026-11-10T00:00:00Z', paused=False, error='', stopped=False,
                      criteria=handlers.hge_tool.Criteria(
                          radius=100.0, population='至少 100 万'),
                      fallback=dict(requested_population='至少 100 亿',
                                    applied_population='至少 100 万',
                                     requested_radius=50, applied_radius=100.0,
                                    requested_want=100, primary_hits=0, primary_scanned=0,
                                     stages=[dict(radius=100.0, population='至少 100 亿'),
                                             dict(radius=100.0, population='至少 10 亿'),
                                             dict(radius=100.0, population='至少 1 亿'),
                                             dict(radius=100.0, population='至少 1000 万'),
                                             dict(radius=100.0, population='至少 100 万')]))
        with patch('agent_tools.handlers.hge_tool.search',
                   lambda criteria, **kwargs: requested.update(criteria=criteria, **kwargs) or result):
            response = run('search_hge', dict(reference='Sol'))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(requested['criteria'].radius, 50)
        self.assertEqual(requested['criteria'].want, 5)
        self.assertEqual(requested['fallback_radius'], 100)
        self.assertEqual(requested['fallback_from_radius'], 50)
        self.assertEqual(requested['criteria'].population, '至少 100 亿')
        self.assertEqual(response['criteria']['radius'], 100.0)
        self.assertEqual(response['criteria']['population'], '至少 100 万')
        self.assertEqual(response['fallback']['requested_radius'], 50)
        self.assertEqual(response['fallback']['applied_radius'], 100.0)
        self.assertEqual(response['fallback']['requested_population'], '至少 100 亿')

    def test_hge_explicit_100_is_strict_but_omitted_radius_can_expand(self):
        calls = []
        def once(criteria, **kwargs):
            calls.append((criteria.radius, criteria.population))
            return dict(rows=[], scanned=0, total=0, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at='2026-11-10T00:00:00Z', criteria=criteria,
                        paused=False, error='', stopped=False)
        with patch.object(handlers.hge_tool, '_search_once', side_effect=once):
            explicit = run('search_hge', {'reference': 'Sol', 'radius': 100, 'want': 1})
            explicit_calls = list(calls)
            calls.clear()
            default = run('search_hge', {'reference': 'Sol', 'want': 1})
            default_calls = list(calls)
        self.assertEqual(explicit['criteria']['radius'], 100)
        self.assertTrue(all(radius == 100 for radius, _ in explicit_calls))
        self.assertEqual([population for _, population in explicit_calls],
                         ['至少 100 亿', '至少 10 亿', '至少 1 亿', '至少 1000 万', '至少 100 万'])
        self.assertEqual(default_calls, [(50, '至少 100 亿'), (100, '至少 100 亿'),
                                         (100, '至少 10 亿'), (100, '至少 1 亿'),
                                         (100, '至少 1000 万'), (100, '至少 100 万')])
        self.assertEqual(default['criteria']['radius'], 100)

    def test_hge_rejects_unmatched_numeric_option(self):
        with patch('agent_tools.handlers.hge_tool.POPULATION_OPTIONS', {'不限': None}), \
                patch('agent_tools.handlers.hge_tool.FRESHNESS_OPTIONS', {'不限': None}):
            response = run('search_hge', dict(reference='Sol', radius=50, population=7))
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertIn('hge_population_options', response['error']['message'])

    def test_engineer_shopping_builds_purchase_conditions(self):
        criteria = SimpleNamespace(origin='Sol', destination='Farseer — Deciat',
                                   jump_range=20.0, conditions=[], landing_pad='',
                                   pledged_power='', max_extra_jumps=1)
        result = dict(rows=[dict(name='X', _shopping_route=dict(total_jumps=1))],
                      total=1, scanned=3, termination=Status.EXHAUSTED, notes=['候选分页已取完'], stopped=False)
        captured = {}
        with patch('agent_tools.handlers.engineer_shopping.build_criteria',
                   lambda *a, **kw: captured.update(args=a, kwargs=kw) or criteria), \
                patch('agent_tools.handlers.engineer_shopping.search',
                      lambda criteria, want, max_pages, stop=None:
                      captured.update(want=want) or result):
            response = run('search_engineer_shopping',
                           dict(origin='Sol', destination='Elvira Martuuk — Khun',
                                jump_range=20, purchases=[{'name': 'Frame Shift Drive', 'class': 5}]))
        self.assertEqual(response['status'], 'ok')
        purchases = captured['args'][4]
        self.assertEqual(purchases[0]['field'], 'modules')
        self.assertEqual(purchases[0]['text'], 'Frame Shift Drive')
        self.assertEqual(purchases[0]['class'], ['5'])
        self.assertTrue(purchases[0]['discounted'])
        self.assertEqual(response['results'][0]['_shopping_route']['total_jumps'], 1)

    def test_engineer_shopping_requires_purchases(self):
        response = run('search_engineer_shopping',
                       dict(origin='Sol', destination='Khun', jump_range=20, purchases=[]))
        self.assertEqual(response['error']['code'], 'invalid_request')

    def test_full_outfitting_local_filter_is_complete_but_not_live(self):
        criteria = SimpleNamespace(reference='Sol', radius=100.0)
        result = dict(rows=[dict(name='Jameson Memorial')], notes=['本地筛完'],
                      scanned=5, total=9000, rejected=1, uncertain=0, incomplete=0,
                      condition_failures=0, stopped=False, complete=True, errors=[],
                      criteria=dict(reference='Sol', radius=100.0),
                      catalog_revision='2026.1', snapshot_created_at='2026-11-01T00:00:00Z')
        captured = {}
        with patch('agent_tools.handlers.full_outfitting.build_criteria',
                   lambda reference, radius, **options:
                   captured.update(reference=reference, radius=radius, options=options) or criteria), \
                patch('agent_tools.handlers.outfitting_snapshot.search',
                      lambda criteria, want, max_pages, stop=None, refresh=False, progress=None:
                      captured.update(refresh=refresh, progress=progress) or result):
            response = run('search_full_outfitting',
                           dict(reference='Sol', radius=100, require_discount=True))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(captured['reference'], 'Sol')
        self.assertEqual(captured['options'], dict(require_discount=True))
        self.assertFalse(captured['refresh'])
        self.assertIsNone(captured['progress'])
        self.assertIn('not live stock', response['coverage']['reason'])
        self.assertIn('refresh=true', response['warnings'][0])

    def test_full_outfitting_progress_callback_reaches_snapshot_search(self):
        criteria = SimpleNamespace(reference='Sol', radius=100.0)
        result = dict(rows=[], notes=[], scanned=0, total=0, rejected=0, uncertain=0,
                      incomplete=0, condition_failures=0, stopped=False, complete=True,
                      errors=[], criteria=dict(reference='Sol', radius=100.0))
        captured = {}
        callback = lambda message, details=None: None
        with patch('agent_tools.handlers.full_outfitting.build_criteria', lambda *a, **kw: criteria), \
                patch('agent_tools.handlers.outfitting_snapshot.search',
                      lambda criteria, want, max_pages, stop=None, refresh=False, progress=None:
                      captured.update(progress=progress) or result):
            response = agent_cli.run_request(
                request('search_full_outfitting', dict(reference='Sol', radius=100)),
                progress=callback)
        self.assertEqual(response['status'], 'ok')
        self.assertIs(captured['progress'], callback)

    def test_full_outfitting_rejects_non_boolean_options(self):
        response = run('search_full_outfitting',
                       dict(reference='Sol', radius=100, require_discount='yes'))
        self.assertEqual(response['error']['code'], 'invalid_request')

    def test_waypoint_route_complete_pools(self):
        criteria = SimpleNamespace(origin='Sol', destination='Deciat')
        result = dict(route=[dict(name='W1', leg_ly=5.0)], stops=1, total_ly=50.0,
                      direct_ly=40.0, extra_ly=10.0, final_leg_ly=5.0, missing=[],
                      endpoint_requirements=[], origin='Sol', destination='Deciat',
                      terminations=[Status.EXHAUSTED] * 2, notes=['1: 候选分页已取完', '2: 候选分页已取完'], groups=[{}, {}])
        with patch('agent_tools.handlers.waypoint_route.Criteria',
                   lambda **kw: SimpleNamespace(validate=lambda: criteria)), \
                patch('agent_tools.handlers.waypoint_route.search',
                      lambda criteria, groups, stop=None: result):
            response = run('search_waypoint_route',
                           dict(origin='Sol', destination='Deciat',
                                groups=[dict(kind='stations', conditions=[]),
                                        dict(kind='systems', conditions=[])]))
        self.assertEqual(response['status'], 'ok')
        self.assertTrue(response['coverage']['route_found'])
        self.assertTrue(all(pool['complete'] for pool in response['coverage']['pools']))
        self.assertEqual(response['stops'], 1)
        self.assertIn('not a galaxy-wide optimum', response['coverage']['reason'])

    def test_waypoint_route_no_route_over_complete_pools_is_ok(self):
        criteria = SimpleNamespace(origin='Sol', destination='Deciat')
        result = dict(route=None, direct_ly=40.0, missing=[1], terminations=[Status.EXHAUSTED], notes=['1: 候选分页已取完'],
                      groups=[{}], origin='Sol', destination='Deciat')
        with patch('agent_tools.handlers.waypoint_route.Criteria',
                   lambda **kw: SimpleNamespace(validate=lambda: criteria)), \
                patch('agent_tools.handlers.waypoint_route.search',
                      lambda criteria, groups, stop=None: result):
            response = run('search_waypoint_route',
                           dict(origin='Sol', destination='Deciat',
                                groups=[dict(kind='systems', conditions=[])]))
        self.assertEqual(response['status'], 'ok')
        self.assertFalse(response['coverage']['route_found'])
        self.assertIn('No feasible route', response['coverage']['reason'])

    def test_waypoint_route_incomplete_pool_is_partial(self):
        criteria = SimpleNamespace(origin='Sol', destination='Deciat')
        result = dict(route=[dict(name='W1')], stops=1, total_ly=50.0, direct_ly=40.0,
                      extra_ly=10.0, missing=[], notes=['1: 达到翻页上限，检索未完成'],
                      groups=[{}], origin='Sol', destination='Deciat')
        with patch('agent_tools.handlers.waypoint_route.Criteria',
                   lambda **kw: SimpleNamespace(validate=lambda: criteria)), \
                patch('agent_tools.handlers.waypoint_route.search',
                      lambda criteria, groups, stop=None: result):
            response = run('search_waypoint_route',
                           dict(origin='Sol', destination='Deciat',
                                groups=[dict(kind='systems', conditions=[])]))
        self.assertEqual(response['status'], 'partial')
        self.assertFalse(response['coverage']['complete'])

    def test_waypoint_route_requires_groups(self):
        response = run('search_waypoint_route', dict(origin='Sol', destination='Deciat'))
        self.assertEqual(response['error']['code'], 'invalid_request')

    def test_waypoint_route_fixed_systems_are_complete_without_pagination(self):
        coords = {'A': (0, 0, 0), 'B': (10, 0, 0), 'X': (2, 0, 0), 'Y': (8, 0, 0)}
        with patch.object(handlers.waypoint_route.eng, 'resolve_ref',
                          side_effect=lambda name: (name, coords[name], False)):
            response = run('search_waypoint_route', dict(
                origin='A', destination='B', max_extra_ly=0,
                groups=[dict(kind='fixed_system', system='X'),
                        dict(kind='fixed_system', system='Y')]))
        self.assertEqual(response['status'], 'ok')
        self.assertTrue(response['coverage']['complete'])
        self.assertEqual([row['system'] for row in response['route']], ['X', 'Y'])
        self.assertTrue(all(p['complete'] for p in response['coverage']['pools']))
        self.assertIn('必经星系已精确核实', response['coverage']['pools'][0]['notes'])

    def test_waypoint_route_destination_optional(self):
        coords = {'A': (0, 0, 0), 'X': (25, 0, 0)}
        with patch.object(handlers.waypoint_route.eng, 'resolve_ref',
                          side_effect=lambda name: (name, coords[name], False)):
            response = run('search_waypoint_route', dict(
                origin='A', max_extra_ly=0, groups=[dict(kind='fixed_system', system='X')]))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['destination'], '')
        self.assertEqual(response['total_ly'], 25)
        self.assertIsNone(response['direct_ly'])
        self.assertIsNone(response['final_leg_ly'])

    def test_colonisation_reports_unknown_records(self):
        info = dict(scanned=9, total=1000, complete=True, unknown=2,
                    reason='', value_field='estimated_mapping_value')
        with patch('agent_tools.handlers.colonisation_tool.search',
                   lambda criteria, stop=None: (info, [dict(name='Colonia')])):
            response = run('search_colonisation', dict(reference='Sol', radius=500))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['coverage']['unknown'], 2)
        self.assertEqual(response['coverage']['value_field'], 'estimated_mapping_value')

    def test_rare_goods_validates_known_sources(self):
        info = dict(complete=True, scanned=11, unverifiable=0, notes=[], corrections=[])
        groups = {'A. Lavigny-Duval': dict(rows=[dict(name='Station')], status='standard')}
        captured = {}
        with patch('agent_tools.handlers.powerplay_tool.search_powerplay',
                   lambda **kw: captured.update(kw) or (info, groups)):
            response = run('search_rare_goods', dict(reference='16 lyrae'))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(captured['reference'], '16 Lyrae')
        self.assertEqual(captured['power'], 'A. Lavigny-Duval')
        self.assertEqual(response['results'][0]['powerplay_power'], 'A. Lavigny-Duval')
        self.assertEqual(response['results'][0]['group_status'], 'standard')

    def test_rare_goods_unknown_source_needs_opt_in(self):
        info = dict(complete=True, scanned=1, unverifiable=0, notes=[], corrections=[])
        groups = {'A. Lavigny-Duval': dict(rows=[], status='standard')}
        with patch('agent_tools.handlers.powerplay_tool.search_powerplay',
                   return_value=(info, groups)) as never:
            response = run('search_rare_goods', dict(reference='Sol'))
            self.assertEqual(response['error']['code'], 'invalid_request')
            self.assertIn('rare_goods_sources', response['error']['message'])
            never.assert_not_called()
            response = run('search_rare_goods', dict(reference='Sol', allow_unknown_source=True))
            self.assertEqual(response['status'], 'ok')
            self.assertEqual(never.call_args.kwargs['reference'], 'Sol')

    def test_rare_goods_rejects_unknown_power(self):
        response = run('search_rare_goods', dict(reference='16 Lyrae', power='Nobody'))
        self.assertEqual(response['error']['code'], 'invalid_request')

    def test_midpoint_reports_geometry(self):
        info = dict(a='Sol', b='Deciat', mid=(1.0, 2.0, 3.0), ab=654.2, complete=True)
        with patch('agent_tools.handlers.eng.midpoint_search', lambda *a, **kw: (info, [dict(name='M')])):
            response = run('search_midpoint', dict(system_a='Sol', system_b='Deciat'))
        self.assertEqual(response['status'], 'ok')
        self.assertEqual(response['coverage']['midpoint'], [1.0, 2.0, 3.0])
        self.assertEqual(response['coverage']['ab_ly'], 654.2)

    def test_midpoint_rejects_string_boolean_and_passes_stop(self):
        bad = run('search_midpoint', dict(system_a='Sol', system_b='Deciat', populated_only='false'))
        self.assertEqual(bad['error']['code'], 'invalid_request')
        seen = {}
        info = dict(a='Sol', b='Deciat', mid=(1.0, 2.0, 3.0), ab=654.2, complete=True)
        def fake_midpoint(*args, **kwargs):
            seen['stop'] = kwargs.get('stop')
            return info, [dict(name='M')]
        with patch('agent_tools.handlers.eng.midpoint_search', fake_midpoint):
            ok = run('search_midpoint', dict(system_a='Sol', system_b='Deciat', populated_only=True))
        self.assertEqual(ok['status'], 'ok')
        self.assertIsNotNone(seen['stop'])

    def test_hge_fallback_error_marks_partial_and_incomplete(self):
        result = dict(rows=[], total=0, scanned=0, complete=True,
                      termination=Status.EXHAUSTED, notes=['候选分页已取完'], stopped=False, paused=False,
                      error='fallback boom')
        with patch('agent_tools.handlers.hge_tool.search', lambda *a, **kw: result):
            response = run('search_hge', dict(material='imperial'))
        self.assertEqual(response['status'], 'partial')
        self.assertFalse(response['coverage']['complete'])
        self.assertEqual(response['errors'], ['fallback boom'])


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def write(self, name, text):
        path = os.path.join(self.temp.name, name)
        with open(path, 'w', encoding='utf-8') as file:
            file.write(text)
        return path

    def output(self, argv):
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = agent_cli.main(argv)
        return code, buffer.getvalue()

    def test_agent_tool_progress_flag_keeps_json_on_stdout(self):
        stdout, stderr = StringIO(), StringIO()

        def fake_request(_request, progress=None):
            self.assertTrue(callable(progress))
            progress('正在请求第1页 (每页100条)', dict(phase='fetch', page=0, pages=5,
                       scanned=0, total=500, hits=0, stage='全部配件商店'))
            return dict(operation='search_full_outfitting', status='ok')

        with patch('sys.stdin', StringIO('{}')), \
                patch.object(agent_cli, 'run_request', side_effect=fake_request), \
                patch.object(agent_cli, 'log_call', lambda *a, **kw: None), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = agent_tool.main('search_full_outfitting', ['--progress'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())['status'], 'ok')
        self.assertIn('[进度]', stderr.getvalue())
        self.assertIn('已扫描 0/500', stderr.getvalue())

    def test_main_single_json_envelope_and_exit_zero(self):
        path = self.write('request.json', json.dumps(request('capabilities')))
        code, text = self.output(['--input', path])
        self.assertEqual(code, 0)
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 1)
        envelope = json.loads(lines[0])
        self.assertEqual(envelope['status'], 'ok')
        self.assertEqual(envelope['operation'], 'capabilities')

    def test_main_invalid_json_exits_one(self):
        path = self.write('bad.json', 'not json')
        code, text = self.output(['--input', path])
        self.assertEqual(code, 1)
        envelope = json.loads(text)
        self.assertEqual(envelope['error']['code'], 'invalid_request')

    def test_main_unknown_operation_exits_one(self):
        path = self.write('request.json', json.dumps(request('nope')))
        code, text = self.output(['--input', path])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['error']['code'], 'unknown_operation')

    def test_main_operation_failed_exits_two(self):
        path = self.write('request.json', json.dumps(request('resolve_system', dict(name='Sol'))))
        with patch('agent_tools.handlers.eng.resolve_ref',
                   lambda name: (_ for _ in ()).throw(TimeoutError('slow'))):
            code, text = self.output(['--input', path])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(text)['error']['code'], 'operation_failed')

    def test_main_pretty_prints_indented_json(self):
        path = self.write('request.json', json.dumps(request('capabilities')))
        code, text = self.output(['--input', path, '--pretty'])
        self.assertEqual(code, 0)
        self.assertGreater(text.count('\n'), 5)
        json.loads(text)

    def test_import_does_not_pull_tkinter(self):
        code = ('import sys; sys.path.insert(0, r"%s"); '
                'sys.path.insert(0, r"%s"); import agent_cli; print("tkinter" in sys.modules)' %
                (SRC, os.path.join(SRC, 'agent_tools')))
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'False')


if __name__ == '__main__':
    unittest.main()
