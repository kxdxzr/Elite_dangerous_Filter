import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from unittest.mock import patch

import hge_cache
import hge_tool
import pve_cache
import pve_tool
import system_snapshot


def system(name='Alpha'):
    return dict(name=name, id64=42, population=100, updated_at='2026-01-01T00:00:00Z',
                controlling_minor_faction='Faction',
                minor_faction_presences=[dict(name='Faction', government='Democracy',
                                              allegiance='Federation', active_states=['Boom'])])


class SharedSnapshotsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'ELITE_FILTER_HGE_CACHE_DIR': self.tmp.name,
                                      'ELITE_FILTER_DATA_DIR': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        pve_cache.clear_memory()
        self.addCleanup(pve_cache.clear_memory)

    def test_old_records_retained_and_cannot_replace_newer(self):
        system_snapshot.save([system()], 'systems/search', 100)
        older = system()
        older['population'] = 1
        system_snapshot.save([older], 'systems/search', 90)
        self.assertEqual(system_snapshot.load('alpha', 100, now=150)['population'], 100)
        self.assertIsNone(system_snapshot.load('alpha', 10, now=150))
        with closing(sqlite3.connect(hge_cache._path())) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM system_snapshots').fetchone()[0], 1)

    def test_incomplete_factions_do_not_overwrite(self):
        system_snapshot.save([system()], 'systems/search', 100)
        bad = system()
        bad['minor_faction_presences'] = [dict(name='Faction')]
        system_snapshot.save([bad], 'systems/search', 110)
        self.assertEqual(system_snapshot.load('Alpha', 100, now=120)['minor_faction_presences'][0]['government'],
                         'Democracy')

    def test_pve_reuses_shared_without_network(self):
        system_snapshot.save([system()], 'systems/search', time.time())
        with patch.object(pve_tool.eng, '_http_json') as http:
            detail = pve_tool.system_details('Alpha')
        http.assert_not_called()
        self.assertEqual(len(pve_tool.eligible_factions(detail)), 1)

    def test_pve_uses_24_hour_age_from_original_fetch(self):
        now = time.time()
        system_snapshot.save([system()], 'systems/search', now - 23 * 3600)
        with patch.object(pve_tool.eng, '_http_json', return_value={'results': [system()]}) as http:
            pve_tool.system_details('Alpha')
            http.assert_not_called()
            with patch('system_snapshot.time.time', return_value=now + 3601):
                pve_tool.system_details('Alpha')
            http.assert_called_once()

    def test_refresh_bypasses_shared_and_saves_network_result(self):
        system_snapshot.save([system()], 'systems/search', time.time())
        new = system()
        new['minor_faction_presences'][0]['allegiance'] = 'Empire'
        with patch.object(pve_tool.eng, '_http_json', return_value={'results': [new]}) as http:
            result = pve_tool.system_details('Alpha', refresh=True)
        http.assert_called_once()
        self.assertEqual(result['minor_faction_presences'][0]['allegiance'], 'Empire')
        self.assertEqual(system_snapshot.load('Alpha', 300)['minor_faction_presences'][0]['allegiance'], 'Empire')

    def test_station_filter_does_not_treat_shared_snapshot_as_station_data(self):
        system_snapshot.save([system()], 'systems/search', time.time())
        row = system()
        row['stations'] = []
        with patch.object(pve_tool.eng, '_http_json', return_value={'results': [row]}) as http:
            detail = pve_tool.system_details('Alpha', require_stations=True)
        http.assert_called_once()
        self.assertEqual(detail['stations'], [])

    def test_hge_search_response_is_available_to_pve(self):
        row = system()
        row.update(x=1, y=0, z=0)
        row['minor_faction_presences'][0]['state'] = 'None'
        criteria = hge_tool.Criteria(reference='Sol', material='federal', want=1, freshness='不限',
                                     population='人口大于 0')
        with patch.object(hge_tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(hge_tool.eng, '_http_json', return_value={'count': 1, 'results': [row]}):
            hge_tool._search_once(criteria, now=hge_tool.datetime.now(hge_tool.timezone.utc),
                                  share_snapshots=True)
        with patch.object(pve_tool.eng, '_http_json') as http:
            self.assertEqual(pve_tool.system_details('Alpha')['name'], 'Alpha')
        http.assert_not_called()
