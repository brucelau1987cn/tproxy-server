import unittest
from monitor import parse_metrics


class ParseMetricsTests(unittest.TestCase):
    def test_parse_real_relay_metrics_and_ignore_comments_or_unrelated_names(self):
        raw = '''# HELP tproxy_sessions_live sessions
# TYPE tproxy_sessions_live gauge
tproxy_sessions_live 2
tproxy_streams_live 7
tproxy_bytes_up_total 296644
tproxy_bytes_down_total 5.885111e+06
unrelated_counter 99
'''
        self.assertEqual(parse_metrics(raw), {'tproxy_sessions_live': 2, 'tproxy_streams_live': 7, 'tproxy_bytes_up_total': 296644, 'tproxy_bytes_down_total': 5885111})


class StateTests(unittest.TestCase):
    def test_rates_reset_unavailable_and_today_are_honest(self):
        from monitor import MetricState
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            state = MetricState(tmp + '/history.sqlite')
            def metrics(up, down):
                return parse_metrics(f'tproxy_sessions_live 1\ntproxy_streams_live 3\ntproxy_bytes_up_total {up}\ntproxy_bytes_down_total {down}\ntproxy_pending_bytes 0\ntproxy_streams_rejected_total 0\ntproxy_backend_dial_failures_total 0\ntproxy_limit_hits_total 0')
            lines = {'direct': {'metrics': metrics(100, 200), 'ready': True, 'pid': 9, 'uptime_seconds': 100}, 'cdn': {'metrics': metrics(20, 40), 'ready': True, 'pid': 10, 'uptime_seconds': 100}}
            state.ingest(1800000000, lines, {}, [])
            first = state.snapshot('1h')
            self.assertIsNone(first['summary']['up_bps'])
            lines['direct']['metrics'] = metrics(150, 300)
            lines['cdn']['metrics'] = metrics(30, 60)
            state.ingest(1800000005, lines, {}, [])
            second = state.snapshot('1h')
            self.assertEqual(second['summary']['up_bps'], 12)
            self.assertEqual(second['summary']['today_up'], 60)
            self.assertEqual(second['summary']['streams'], 6)
            lines['direct']['pid'] = 11
            lines['direct']['metrics'] = metrics(2, 4)
            state.ingest(1800000010, lines, {}, [])
            third = state.snapshot('1h')
            self.assertTrue(third['lines'][0]['reset'])
            self.assertIsNone(third['lines'][0]['up_bps'])
            lines['cdn'] = {'error': 'unavailable', 'ready': False}
            state.ingest(1800000015, lines, {}, [])
            bad = state.snapshot('1h')
            self.assertFalse(bad['lines'][1]['ok'])
            self.assertIsNone(bad['lines'][1]['streams'])
            self.assertEqual(bad['summary']['health'], 'degraded')
            self.assertFalse(bad['history']['points'][-1]['valid'])
            state.close()

    def test_partial_metrics_are_unavailable_and_persisted_history_survives(self):
        from monitor import MetricState
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            db = tmp + '/history.sqlite'
            state = MetricState(db)
            state.ingest(1800000000, {'direct': {'metrics': {'tproxy_sessions_live': 0}, 'ready': True}, 'cdn': {'error': 'offline'}}, {}, [])
            self.assertFalse(state.snapshot('1h')['lines'][0]['ok'])
            state.close()
            again = MetricState(db)
            self.assertEqual(len(again.history('1h', 1800000001)), 1)
            self.assertRaises(ValueError, again.snapshot, '../../')
            again.close()


if __name__ == '__main__':
    unittest.main()
