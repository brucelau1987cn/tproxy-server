"""History feature regressions; all data and databases are disposable fixtures."""
import tempfile
import time
import unittest
from unittest.mock import patch
from monitor import MetricState
from test_resilience import sources


class HistoryUpgradeTests(unittest.TestCase):
    def test_split_history_persists_without_merging_an_unavailable_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/history.sqlite'
            state = MetricState(path)
            now = int(time.time()) // 15 * 15
            state.ingest(now, sources(), {}, [])
            inputs = sources(150, 300)
            inputs['cdn'] = {'error': 'offline'}
            state.ingest(now + 15, inputs, {}, [])
            with patch('monitor.time.time', return_value=now + 15):
                history = state.snapshot('1h')['history']
            self.assertIn('lines', history)
            direct = history['lines']['direct']['points'][-1]
            cdn = history['lines']['cdn']['points'][-1]
            self.assertTrue(direct['valid'])
            self.assertAlmostEqual(direct['up_bps'], 50 / 15)
            self.assertFalse(cdn['valid'])
            self.assertIsNone(cdn['up_bps'])
            self.assertIsNone(cdn['streams'])
            state.close()
            again = MetricState(path)
            self.assertEqual(again.history('1h', now + 15, line='direct')[-1], direct)
            again.close()

    def test_daily_observed_only_unknown_days_and_thirty_local_calendar_days(self):
        from datetime import datetime, timezone, timedelta
        tz = timezone(timedelta(hours=8))
        now = datetime(2027, 1, 31, 1, tzinfo=tz).timestamp()
        with tempfile.TemporaryDirectory() as tmp:
            state = MetricState(tmp + '/history.sqlite')
            state.ingest(now - 30 * 86400, sources(), {}, [])
            state.ingest(now - 29 * 86400, sources(), {}, [])
            state.ingest(now - 29 * 86400 + 5, sources(120, 240), {}, [])
            state.ingest(now, sources(), {}, [])
            with patch('monitor.time.time', return_value=now):
                value = state.snapshot('1h')
            self.assertIn('daily', value)
            daily = value['daily']
            self.assertEqual({k: daily[k] for k in ('timezone', 'coverage', 'retention_days')},
                             {'timezone': 'Asia/Shanghai', 'coverage': 'observed', 'retention_days': 30})
            self.assertEqual([d['day'] for d in daily['days']], ['2027-01-02', '2027-01-31'])
            self.assertEqual(daily['days'][0]['up'], 40)
            self.assertEqual(daily['days'][0]['intervals'], 2)
            self.assertEqual(daily['days'][0]['started_at'], now - 29 * 86400)
            self.assertIsNone(daily['days'][1]['up'])
            self.assertIsNone(daily['days'][1]['down'])
            self.assertTrue(daily['days'][1]['incomplete'])
            self.assertEqual(state.db.execute('SELECT COUNT(*) FROM daily').fetchone()[0], 2)
            state.close()

    def test_split_history_nulls_invalid_buckets_and_inserts_gaps_after_outage(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = MetricState(tmp + '/history.sqlite')
            now = int(time.time()) // 15 * 15
            state.ingest(now, sources(), {}, [])
            state.ingest(now + 5, sources(150, 250), {}, [])
            state.ingest(now + 10, {'cdn': sources()['cdn']}, {}, [])
            state.ingest(now + 75, sources(200, 300), {}, [])
            points = state.history('1h', now + 75, line='direct')
            self.assertIsNone(points[0]['up_bps'])
            self.assertFalse(points[0]['valid'])
            self.assertEqual([point['ts'] for point in points], list(range(now, now + 76, 15)))
            for point in points[1:-1]:
                self.assertEqual(point, dict(ts=point['ts'], up_bps=None, down_bps=None, streams=None, valid=False))
            self.assertIsNone(points[-1]['up_bps'])
            state.close()

    def test_unknown_pid_does_not_claim_same_process_rates_or_daily_increments(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = MetricState(tmp + '/history.sqlite')
            now = int(time.time())
            first, second = sources(), sources(150, 300)
            for inputs in (first, second):
                for line in inputs.values():
                    line['pid'] = None
            state.ingest(now, first, {}, [])
            state.ingest(now + 5, second, {}, [])
            snapshot = state.snapshot('1h')
            self.assertIsNone(snapshot['lines'][0]['up_bps'])
            self.assertIsNone(snapshot['summary']['today_up'])
            state.close()

    def test_existing_database_additive_migration_preserves_daily_and_never_invents_line_history(self):
        import sqlite3
        now = int(time.time())
        from datetime import datetime, timezone, timedelta
        day = datetime.fromtimestamp(now, timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + '/history.sqlite'
            old = sqlite3.connect(path)
            old.execute('CREATE TABLE samples(ts INTEGER PRIMARY KEY, up_bps REAL, down_bps REAL, streams INTEGER, valid INTEGER)')
            old.execute('CREATE TABLE daily(day TEXT PRIMARY KEY, up INTEGER NOT NULL, down INTEGER NOT NULL)')
            old.execute('CREATE TABLE coverage(day TEXT PRIMARY KEY, started REAL, intervals INTEGER, incomplete INTEGER)')
            old.execute('INSERT INTO samples VALUES(?,?,?,?,?)', (now - 15, 12, 24, 4, 1))
            old.execute('INSERT INTO daily VALUES(?,?,?)', (day, 100, 200))
            old.execute('INSERT INTO coverage VALUES(?,?,?,?)', (day, now - 3600, 20, 1))
            old.commit()
            old.close()
            state = MetricState(path)
            self.assertEqual(state.history('1h', now)[0]['up_bps'], 12)
            self.assertEqual(state.history('1h', now, line='direct'), [])
            state.ingest(now, sources(), {}, [])
            view = state.snapshot('1h')['daily']['days'][0]
            self.assertEqual(view['up'], 100)
            self.assertEqual(view['started_at'], now - 3600)
            state.close()
            state = MetricState(path)
            self.assertEqual(state.db.execute('SELECT up,down FROM daily').fetchone(), (100, 200))
            state.close()


if __name__ == '__main__':
    unittest.main()
