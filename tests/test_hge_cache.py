import copy
import os
import tempfile
from search_status import Status
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import hge_cache
import hge_tool as tool


NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def row(ident, population=200_000_000, age=1, state='None'):
    return dict(id64=ident, name=f'System {ident}', x=ident, y=0, z=0,
                population=population, updated_at=(NOW - timedelta(hours=age)).isoformat(),
                controlling_minor_faction='Controller',
                minor_faction_presences=[dict(name='Controller', allegiance='Federation', state=state)])


class HgeCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'ELITE_FILTER_DATA_DIR': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.criteria = tool.Criteria(reference='Sol', material='federal', want=2)

    def save(self, rows):
        hge_cache.save(rows, NOW, tool.RULES, tool.candidate,
                       lambda material: replace(self.criteria, material=material,
                                                population='人口大于 0', freshness='近 24 小时'))

    def test_only_matching_recent_positive_population_and_expiry(self):
        self.save([row(1), row(2, population=100_000_000), row(3, age=25),
                   row(4, state='War')])
        self.assertEqual([x['id64'] for x in hge_cache.load('federal', NOW)], [1, 2])
        self.assertEqual(hge_cache.load('imperial', NOW), [])
        self.assertEqual(hge_cache.load('federal', NOW + timedelta(hours=24)), [])
        with hge_cache._connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 2)

    def test_low_population_cache_waits_for_high_online_exhaustion(self):
        low = row(1, population=100_000_000)
        self.save([low])
        stages = []
        def search_once(criteria, **kwargs):
            stages.append(criteria.population)
            return dict(rows=[], total=0, scanned=0, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at=NOW.isoformat(), criteria=criteria, paused=False,
                        error='', stopped=False)
        emitted = []
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json', return_value={'record': low}), \
             patch.object(tool, '_search_once', side_effect=search_once):
            result = tool.search(replace(self.criteria, want=1), now=NOW,
                                 on_results=lambda rows: emitted.extend(rows))
        self.assertEqual(stages, ['至少 100 亿', '至少 100 亿', '至少 10 亿', '至少 1 亿'])
        self.assertEqual([x['id64'] for x in result['rows']], [1])
        self.assertEqual([x['id64'] for x in emitted], [1])

    def test_incomplete_high_search_never_emits_low_cache(self):
        low = row(1, population=10_000_000)
        self.save([low])
        def search_once(criteria, **kwargs):
            return dict(rows=[], total=10000, scanned=500, notes=['达到翻页上限'],
                        fetched_at=NOW.isoformat(), criteria=criteria, paused=True,
                        error='', stopped=False)
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json') as http, \
             patch.object(tool, '_search_once', side_effect=search_once):
            result = tool.search(replace(self.criteria, want=1), now=NOW)
        self.assertEqual(result['rows'], [])
        self.assertTrue(result['paused'])
        http.assert_not_called()

    def test_low_cache_requires_current_state_and_population(self):
        self.save([row(1, population=10_000_000)])
        stages = []
        def search_once(criteria, **kwargs):
            stages.append(criteria.population)
            return dict(rows=[], total=0, scanned=0, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at=NOW.isoformat(), criteria=criteria, paused=False,
                        error='', stopped=False)
        changed = row(1, population=10_000_000, state='War')
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json', return_value={'record': changed}), \
             patch.object(tool, '_search_once', side_effect=search_once):
            result = tool.search(replace(self.criteria, want=1), now=NOW)
        self.assertEqual(result['rows'], [])
        self.assertEqual(hge_cache.load('federal', NOW), [])
        self.assertIn('至少 1000 万', stages)

    def test_population_boundary_is_excluded_from_high_online_tier(self):
        boundary = row(1, population=100_000_000)
        above = row(2, population=100_000_001)
        criteria = replace(self.criteria, population='至少 1 亿', want=1)
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json', return_value={'count': 2, 'results': [boundary, above]}):
            result = tool._search_once(criteria, now=NOW, exclude_exact_population=100_000_000)
        self.assertEqual([item['id64'] for item in result['rows']], [2])

    def test_fallback_ending_at_boundary_retains_exact_population(self):
        boundary = row(1, population=100_000_000)
        for use_cache, warm_cache in ((False, False), (True, False), (True, True)):
            with self.subTest(use_cache=use_cache, warm_cache=warm_cache):
                emitted = []
                with patch.object(tool.hge_cache, 'load',
                                  return_value=[boundary] if warm_cache else []), \
                     patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
                     patch.object(tool.eng, '_http_json',
                                  return_value={'count': 1, 'results': [copy.deepcopy(boundary)]}):
                    result = tool.search(
                        replace(self.criteria, want=1), now=NOW, use_cache=use_cache,
                        fallback_population='至少 1 亿',
                        on_results=lambda rows: emitted.extend(rows))
                self.assertEqual([item['id64'] for item in result['rows']], [1])
                self.assertEqual([item['id64'] for item in emitted], [1])
                self.assertFalse(result['paused'])
                self.assertFalse(result['error'])

    def test_dedicated_cache_shared_across_isolated_data_directories(self):
        shared = os.path.join(self.tmp.name, 'shared')
        with patch.dict(os.environ, {'ELITE_FILTER_HGE_CACHE_DIR': shared,
                                     'ELITE_FILTER_DATA_DIR': os.path.join(self.tmp.name, 'first')}):
            self.save([row(1)])
        with patch.dict(os.environ, {'ELITE_FILTER_HGE_CACHE_DIR': shared,
                                     'ELITE_FILTER_DATA_DIR': os.path.join(self.tmp.name, 'second')}):
            self.assertEqual([x['id64'] for x in hge_cache.load('federal', NOW)], [1])
        with patch.dict(os.environ, {'ELITE_FILTER_HGE_CACHE_DIR': '',
                                     'ELITE_FILTER_DATA_DIR': os.path.join(self.tmp.name, 'second')}):
            self.assertEqual(hge_cache.load('federal', NOW), [])

    def test_online_revalidation_streams_and_stops_at_target(self):
        self.save([row(1), row(2), row(3)])
        emitted = []
        def fetch(url, **kwargs):
            return {'record': row(int(url.rsplit('/', 1)[1]))}
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json', side_effect=fetch) as http, \
             patch.object(tool, '_search_uncached') as search:
            result = tool.search(self.criteria, now=NOW, on_results=lambda rows: emitted.extend(rows))
        self.assertEqual([x['id64'] for x in result['rows']], [1, 2])
        self.assertEqual([x['id64'] for x in emitted], [1, 2])
        self.assertEqual(http.call_count, 2)
        search.assert_not_called()

    def test_invalid_cache_entry_removed_and_missing_results_fall_back(self):
        self.save([row(1), row(2)])
        stale = row(1, state='War')
        fallback_row = row(3)
        fallback_result = dict(rows=[fallback_row], total=1, scanned=1, termination=Status.TARGET, notes=['已达到所需结果数'],
                               fetched_at=NOW.isoformat(), criteria=self.criteria,
                               paused=False, error='', stopped=False)
        def fetch(url, **kwargs):
            ident = int(url.rsplit('/', 1)[1])
            return {'record': copy.deepcopy(stale if ident == 1 else row(ident))}
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json', side_effect=fetch), \
             patch.object(tool, '_search_uncached', return_value=fallback_result) as search:
            result = tool.search(self.criteria, now=NOW)
        self.assertEqual([x['id64'] for x in result['rows']], [2, 3])
        self.assertEqual(search.call_args.args[0].want, 1)
        self.assertIn(('id64', 2), search.call_args.kwargs['exclude_keys'])
        self.assertNotIn(1, [x['id64'] for x in hge_cache.load('federal', NOW)])

    def test_failed_verification_never_returns_cached_record(self):
        self.save([row(1)])
        fallback = dict(rows=[], total=0, scanned=0, termination=Status.EXHAUSTED, notes=['候选分页已取完'],
                        fetched_at=NOW.isoformat(), criteria=self.criteria,
                        paused=False, error='', stopped=False)
        with patch.object(tool.eng, 'resolve_ref', return_value=('Sol', (0, 0, 0), False)), \
             patch.object(tool.eng, '_http_json', side_effect=OSError('offline')), \
             patch.object(tool, '_search_uncached', return_value=fallback):
            result = tool.search(self.criteria, now=NOW)
        self.assertEqual(result['rows'], [])
        self.assertEqual(len(hge_cache.load('federal', NOW)), 1)
