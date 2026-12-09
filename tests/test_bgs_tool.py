"""Offline tests for the single-system BGS CLI."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'src' / 'agent_tools'))
import bgs_tool
import agent_cli


def system():
    return dict(name='Sol', id64=10477373803, x=0, y=0, z=0,
                controlling_minor_faction='First', updated_at='2026-12-01T00:00:00Z',
                minor_faction_presences=[
                    dict(name='Second', influence=.2, state='None',
                         active_states=['Civil War', 'Boom'], pending_states=['Election']),
                    dict(name='First', influence=.7, state='War', active_states=['War']),
                    dict(name='Unknown', state='None')])


class BGSTests(unittest.TestCase):
    def test_exact_match_and_counts(self):
        with patch.object(bgs_tool.eng, '_http_json', return_value={
            'results': [dict(name='Solati'), system()]}) as http:
            result = bgs_tool.lookup('sol')
        self.assertFalse(result['system']['corrected'])
        self.assertEqual([f['name'] for f in result['factions']], ['First', 'Second', 'Unknown'])
        self.assertEqual(result['factions'][0]['influence_percent'], 70)
        self.assertIsNone(result['factions'][2]['influence_percent'])
        self.assertEqual(result['faction_counts']['at_war'], 2)
        self.assertEqual(result['faction_counts']['controlling'], 1)
        self.assertEqual(result['faction_counts']['by_active_state']['War'], 1)
        self.assertTrue(http.call_args.kwargs['compressed'])

    def test_correction_is_warned(self):
        with patch.object(bgs_tool.eng, '_http_json', side_effect=[
            {'results': []}, {'results': [system()]}]), \
                patch.object(bgs_tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), True)):
            response = agent_cli.run_request({'operation': 'get_system_bgs', 'arguments': {'system': 'Slo'}})
        self.assertEqual(response['status'], 'ok')
        self.assertTrue(response['system']['corrected'])
        self.assertIn('Slo', response['warnings'][0])
        self.assertIn('Sol', response['warnings'][0])

    def test_unresolved_and_empty(self):
        with patch.object(bgs_tool.eng, '_http_json', return_value={'results': []}) as http, \
                patch.object(bgs_tool.eng, 'resolve_ref', side_effect=ValueError('suggestion')):
            response = agent_cli.run_request({'operation': 'get_system_bgs', 'arguments': {'system': 'bad'}})
            self.assertEqual(response['error']['code'], 'invalid_request')
            self.assertIn('suggestion', response['error']['message'])
            http.reset_mock()
            response = agent_cli.run_request({'operation': 'get_system_bgs', 'arguments': {'system': ''}})
            self.assertEqual(response['error']['code'], 'invalid_request')
            http.assert_not_called()

    def test_missing_factions_is_partial_not_empty(self):
        row = system()
        del row['minor_faction_presences']
        with patch.object(bgs_tool.eng, '_http_json', return_value={'results': [row]}):
            response = agent_cli.run_request({'operation': 'get_system_bgs', 'arguments': {'system': 'Sol'}})
        self.assertEqual(response['status'], 'partial')
        self.assertIsNone(response['factions'])
        self.assertIsNone(response['faction_counts'])

    def test_invalid_response_and_missing_canonical(self):
        with patch.object(bgs_tool.eng, '_http_json', return_value={}):
            self.assertEqual(agent_cli.run_request({'operation': 'get_system_bgs',
                'arguments': {'system': 'Sol'}})['status'], 'error')
        with patch.object(bgs_tool.eng, '_http_json', return_value={'results': []}), \
                patch.object(bgs_tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), True)):
            self.assertEqual(agent_cli.run_request({'operation': 'get_system_bgs',
                'arguments': {'system': 'Slo'}})['error']['code'], 'operation_failed')

    def test_malformed_state_list_is_partial(self):
        row = system()
        row['minor_faction_presences'][0]['active_states'] = 'War'
        with patch.object(bgs_tool.eng, '_http_json', return_value={'results': [row]}):
            result = bgs_tool.lookup('Sol')
        self.assertFalse(result['complete'])
        self.assertIsNone(result['faction_counts'])


if __name__ == '__main__':
    unittest.main()
