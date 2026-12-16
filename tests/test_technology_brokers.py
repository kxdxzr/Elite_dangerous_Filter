import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import build_technology_brokers as builder
import technology_brokers as tool


def row(name, category, distance, arrival, kind='Coriolis Starport'):
    return dict(id=name, name=name, system_name=name + ' System', system_x=distance,
                system_y=0, system_z=0, technology_broker=category,
                distance_to_arrival=arrival, type=kind)


class TechnologyBrokerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'directory.sqlite3')
        env = patch.dict(os.environ, {'ELITE_FILTER_TECHNOLOGY_BROKERS_DB': self.path})
        env.start()
        self.addCleanup(env.stop)

    def write(self, records):
        db = sqlite3.connect(self.path)
        try:
            db.execute('CREATE TABLE brokers (category TEXT, id TEXT, data TEXT)')
            db.execute('CREATE TABLE metadata (key TEXT, value TEXT)')
            db.execute('INSERT INTO metadata VALUES (?, ?)', ('snapshot', json.dumps({'coverage': {}})))
            db.executemany('INSERT INTO brokers VALUES (?, ?, ?)',
                           [(kind, item['id'], json.dumps(item)) for kind, item in records])
            db.commit()
        finally:
            db.close()

    def test_categories_distance_policy_and_dodec_guardian_exclusion(self):
        self.write([
            ('Human', row('H', 'Human', 10, 100)),
            ('Guardian', row('Dodec', 'Guardian', 1, 100, 'Dodec Starport')),
            ('Guardian', row('G', 'Guardian', 20, 5000)),
            ('Sirius', row('S far', None, 10, 5001)),
            ('Sirius', row('S near', None, 110, 5000)),
            ('Rescue', row('R far', None, 10, 5001)),
            ('Rescue', row('R near', None, 111, 5000)),
        ])
        with patch.object(tool.eng, 'resolve_ref', side_effect=AssertionError('unexpected network')):
            result = tool.search('Sol')
        self.assertEqual([item['name'] for item in result['rows']], ['H', 'G', 'S near', 'R far'])

    def test_missing_arrival_excluded_but_far_only_station_returned(self):
        self.write([('Human', row('H', 'Human', 10, None)),
                    ('Guardian', row('G', 'Guardian', 10, 6000))])
        self.assertEqual([item['name'] for item in tool.search('Sol')['rows']], ['G'])

    def test_far_only_station_still_respects_radius(self):
        self.write([('Guardian', row('Farther', 'Guardian', 201, 5001)),
                    ('Guardian', row('Nearest', 'Guardian', 200, 6000))])
        self.assertEqual([item['name'] for item in tool.search('Sol', 200)['rows']], ['Nearest'])
        self.assertEqual(tool.search('Sol', 199)['rows'], [])

    def test_builder_dodec_only_human_and_specials_separated(self):
        def fetch(filters, **kwargs):
            if 'technology_broker' in filters:
                kind = filters['technology_broker']['value'][0]
                yield row(kind, kind, 10, 100)
                if kind == 'Guardian':
                    yield row('Dodec', kind, 5, 100, 'Dodec Starport')
                    yield row(builder.SIRIUS[0], kind, 4, 100, 'Mega ship')
            elif 'distance' in filters:
                yield row('Dodec', 'Guardian', 5, 100, 'Dodec Starport')
            elif filters['name']['value'] == 'Rescue Ship':
                item = row('Rescue Ship Test', None, 30, 100, 'Mega ship')
                item.update(updated_at='2026-12-01T00:00:00Z', services=[{'name': 'Technology Broker'}])
                yield item
            else:
                yield row(filters['name']['value'][0], None, 40, 100, 'Mega ship')
        target = os.path.join(self.tmp.name, 'built.sqlite3')
        with patch.object(builder, 'fetch_pages', side_effect=fetch):
            _, meta = builder.build(target)
        self.assertEqual(meta['counts'], {'Human': 2, 'Guardian': 1, 'Sirius': 5, 'Rescue': 1})
        self.assertTrue(meta['coverage']['Rescue'])
        self.assertIn('not independently verified', meta['coverage_assumptions']['Rescue'])

    def test_pagination_index_changes_are_retained_but_marked_incomplete(self):
        pages = [
            {'count': 100, 'results': [{'id': str(index)} for index in range(100)]},
            {'count': 101, 'results': [{'id': '100'}]},
        ]
        status = {'complete': True}
        with patch.object(builder.eng, '_http_json', side_effect=pages):
            rows = list(builder.fetch_pages({'type': {'value': ['Dodec Starport']}}, status=status))
        self.assertEqual(len(rows), 101)
        self.assertFalse(status['complete'])
