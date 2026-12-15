"""Offline process-level checks of the individual agent entry points."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1] / 'src' / 'agent_tools'
NAMES = ('search_systems', 'search_stations', 'search_pve', 'search_hge',
         'search_engineer_shopping', 'search_full_outfitting', 'search_waypoint_route',
         'search_colonisation', 'search_rare_goods', 'search_midpoint',
          'resolve_system', 'read_current_system', 'get_system_bgs',
          'search_material_traders', 'refresh_material_traders', 'search_technology_brokers',
          'search_carrier_parking')


def call(name, data=None, *args):
    return subprocess.run([sys.executable, str(TOOLS / (name + '.py')), *args],
                          input=json.dumps(data) if data is not None else '',
                          capture_output=True, text=True, encoding='utf-8', timeout=30)


class AgentToolEntriesTests(unittest.TestCase):
    def test_logging_for_entry_and_dispatcher_without_request_data(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, ELITE_FILTER_DATA_DIR=directory)
            for script, data in (
                ('get_system_bgs', {'system': 'private-system', 'request_id': 'private-id'}),
                ('agent_cli', {'operation': 'get_system_bgs', 'arguments': {'system': ''},
                               'request_id': 'private-id'}),
            ):
                if script == 'get_system_bgs':
                    data = {'arguments': {'system': ''}, 'request_id': 'private-id'}
                process = subprocess.run([sys.executable, str(TOOLS / (script + '.py'))],
                                         input=json.dumps(data), capture_output=True,
                                         text=True, encoding='utf-8', env=env, timeout=30)
                self.assertEqual(process.returncode, 1)
                self.assertEqual(json.loads(process.stdout)['status'], 'error')
            text = (Path(directory) / 'agent_cli.log.jsonl').read_text(encoding='utf-8')
            events = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([item['event'] for item in events], ['start', 'finish', 'start', 'finish'])
            self.assertTrue(all(item['operation'] == 'get_system_bgs' for item in events))
            self.assertEqual(events[1]['error_code'], 'invalid_request')
            self.assertNotIn('private-id', text)
            self.assertNotIn('private-system', text)

    def test_log_directory_override_is_separate_from_data(self):
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as logs:
            env = dict(os.environ, ELITE_FILTER_DATA_DIR=data, ELITE_FILTER_CLI_LOG_DIR=logs)
            process = subprocess.run([sys.executable, str(TOOLS / 'get_system_bgs.py')],
                                     input='{}', capture_output=True, text=True,
                                     encoding='utf-8', env=env, timeout=30)
            self.assertEqual(process.returncode, 1)
            self.assertTrue((Path(logs) / 'agent_cli.log.jsonl').is_file())
            self.assertFalse((Path(data) / 'agent_cli.log.jsonl').exists())

    def test_each_entry_describes_its_own_operation(self):
        for name in NAMES:
            with self.subTest(name=name):
                process = call(name, None, '--describe')
                self.assertEqual(process.returncode, 0, process.stderr)
                response = json.loads(process.stdout)
                self.assertEqual(response['status'], 'ok')
                self.assertEqual(response['operation'], name)
                self.assertIsInstance(response['arguments'], dict)

    def test_simple_input_returns_structured_error(self):
        process = call('search_systems', {})
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)['error']['code'], 'invalid_request')

    def test_envelope_preserves_request_id(self):
        process = call('search_systems', {'arguments': {}, 'request_id': 'test'})
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)['request_id'], 'test')

    def test_bad_json_yields_one_error_object(self):
        process = subprocess.run([sys.executable, str(TOOLS / 'read_current_system.py')],
                                 input='not json', capture_output=True, text=True,
                                 encoding='utf-8', timeout=30)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)['error']['code'], 'invalid_request')
