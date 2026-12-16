import os
import tempfile
import unittest
from unittest.mock import patch

import material_traders as tool


class MaterialTraderDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {'ELITE_FILTER_MATERIAL_TRADERS_DB':
                                      os.path.join(self.temp.name, 'traders.sqlite3')})
        env.start()
        self.addCleanup(env.stop)

    def response(self, url, payload, **kwargs):
        kind = payload['filters']['material_trader']['value'][0]
        return {'count': 1, 'results': [dict(id=kind, name=kind + ' Port',
            system_name=kind + ' System', system_x=1, system_y=0, system_z=0,
            material_trader=kind, distance_to_arrival=5000, updated_at='2026-01-01T00:00:00Z')]}

    def test_refresh_and_local_three_category_search(self):
        with patch.object(tool.eng, '_http_json', side_effect=self.response):
            info = tool.refresh()
        self.assertEqual(info['saved'], 3)
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)):
            result = tool.search('Sol')
        self.assertEqual([row['material_trader'] for row in result['rows']], list(tool.KINDS))
        self.assertTrue(all(row['distance'] == 1 for row in result['rows']))

    def test_failed_refresh_keeps_previous_snapshot(self):
        with patch.object(tool.eng, '_http_json', side_effect=self.response):
            tool.refresh()
        with patch.object(tool.eng, '_http_json', return_value={'count': 2, 'results': []}):
            with self.assertRaises(ValueError):
                tool.refresh()
        result = tool.search('Raw System')
        self.assertEqual(len(result['rows']), 3)

    def test_known_reference_is_fully_offline(self):
        with patch.object(tool.eng, '_http_json', side_effect=self.response):
            tool.refresh()
        with patch.object(tool.eng, 'resolve_ref', side_effect=AssertionError('unexpected network')):
            result = tool.search('Raw System')
        self.assertEqual(result['reference'], 'Raw System')
        self.assertEqual(len(result['rows']), 3)

    def test_sol_reference_is_fully_offline(self):
        with patch.object(tool.eng, '_http_json', side_effect=self.response):
            tool.refresh()
        with patch.object(tool.eng, 'resolve_ref', side_effect=AssertionError('unexpected network')):
            result = tool.search('Sol')
        self.assertEqual(result['reference'], 'Sol')
        self.assertTrue(all(row['distance'] == 1 for row in result['rows']))

    def test_far_arrival_only_if_near_station_adds_over_100_ly(self):
        def response(url, payload, **kwargs):
            kind = payload['filters']['material_trader']['value'][0]
            def station(name, x, arrival):
                return dict(name=name, system_name=name + ' System', system_x=x, system_y=0, system_z=0,
                            material_trader=kind, distance_to_arrival=arrival)
            if kind == 'Raw':
                rows = [station('Far Raw', 10, 5001), station('Near Raw', 110, 5000)]
            elif kind == 'Manufactured':
                rows = [station('Far Man', 10, 5001), station('Near Man', 110.1, 5000)]
            else:
                rows = [station('Unknown', 1, None), station('Far Encoded', 2, 5001)]
            return {'count': len(rows), 'results': rows}
        with patch.object(tool.eng, '_http_json', side_effect=response):
            tool.refresh()
        result = tool.search('Sol')
        self.assertEqual([row['name'] for row in result['rows']], ['Near Raw', 'Far Man', 'Far Encoded'])

    def test_far_only_station_still_respects_radius(self):
        def response(url, payload, **kwargs):
            kind = payload['filters']['material_trader']['value'][0]
            return {'count': 2, 'results': [
                dict(name='Farther', system_name='A', system_x=201, system_y=0, system_z=0,
                     material_trader=kind, distance_to_arrival=5001),
                dict(name='Nearest', system_name='B', system_x=200, system_y=0, system_z=0,
                     material_trader=kind, distance_to_arrival=6000)]}
        with patch.object(tool.eng, '_http_json', side_effect=response):
            tool.refresh()
        self.assertEqual([row['name'] for row in tool.search('Sol', 200)['rows']],
                         ['Nearest'] * 3)
        self.assertEqual(tool.search('Sol', 199)['rows'], [])

    def test_far_station_not_used_if_near_is_just_outside_radius(self):
        def response(url, payload, **kwargs):
            kind = payload['filters']['material_trader']['value'][0]
            rows = [dict(name='Far', system_name='A', system_x=190, system_y=0, system_z=0,
                         material_trader=kind, distance_to_arrival=5001),
                    dict(name='Near', system_name='B', system_x=201, system_y=0, system_z=0,
                         material_trader=kind, distance_to_arrival=100)]
            return {'count': 2, 'results': rows}
        with patch.object(tool.eng, '_http_json', side_effect=response):
            tool.refresh()
        self.assertEqual(tool.search('Sol', 200)['rows'], [])

    def test_bundled_path_is_independent_of_runtime_data_directory(self):
        with patch.dict(os.environ, {'ELITE_FILTER_MATERIAL_TRADERS_DB': '',
                                     'ELITE_FILTER_DATA_DIR': self.temp.name}):
            filename = tool.path().replace('\\', '/')
        self.assertTrue(filename.endswith('/assets/material_traders/default.sqlite3'))
        self.assertNotIn(self.temp.name.replace('\\', '/'), filename)
