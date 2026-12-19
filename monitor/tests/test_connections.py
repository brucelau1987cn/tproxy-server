"""Connection fixtures are synthetic, never relay credentials or production IPs."""
import copy
import json
import unittest
from unittest.mock import patch


def payload(ts=1800000000, **overrides):
    session = dict(id='ab' * 16, profile='default', client_ip='192.0.2.1', carrier='websocket-lanes',
                   created_at=ts - 30, last_activity_at=ts - 2, streams=2,
                   bytes_up=100, bytes_down=200, pending_bytes=0)
    session.update(overrides)
    return dict(generated_at=ts, total=1, truncated=False, sessions=[session])


class ConnectionTests(unittest.TestCase):
    def test_fetch_allowlists_output_and_uses_fixed_bounded_loopback_target(self):
        import connections
        calls = []
        raw = payload()
        raw['token'] = 'secret-top'
        raw['sessions'][0]['token'] = 'secret-session'
        def get(port, path, limit):
            calls.append((port, path, limit))
            return json.dumps(raw).encode()
        import os
        with patch.object(connections, 'PORTS', {'direct':8081,'cdn':8083}):
            result = connections.fetch_connections('cdn', get=get, now=1800000000)
        self.assertTrue(result['available'])
        self.assertEqual(calls, [(8083, '/connections', 1048576)])
        self.assertEqual(result['data'], payload())
        self.assertNotIn('secret', json.dumps(result))

    def test_profile_accepts_go_utf8_labels_as_text_with_byte_limit(self):
        import connections
        for profile in ('中文 / 直连: 主线', 'Primary / Chrome: 1', '中' * 21 + 'a', '<script>label</script>'):
            with self.subTest(profile=profile):
                raw = payload(profile=profile)
                raw['sessions'][0]['secret'] = 'never-forward'
                result = connections.fetch_connections('direct', get=lambda *a: json.dumps(raw).encode(), now=1800000000)
                self.assertTrue(result['available'])
                state = connections.ConnectionState()
                state.ingest(1800000000, {'direct': result})
                item = state.snapshot(now=1800000000)['items'][0]
                self.assertEqual(item['profile'], profile)
                self.assertNotIn('never-forward', json.dumps(item))
        for profile in ('', '中' * 22, '中' * 21 + 'ab', 'line\nname', 'nul\x00name', 'del\x7fname', 'c1\x85name', '\ud800', None, 12):
            with self.subTest(rejected=repr(profile)):
                result = connections.fetch_connections('direct', get=lambda *a: json.dumps(payload(profile=profile)).encode(), now=1800000000)
                self.assertEqual(result, {'available': False, 'error': '连接详情暂不可用'})

    def test_stale_uses_oldest_available_upstream_sample_not_collection_time(self):
        import connections
        now = 1800000000
        state = connections.ConnectionState()
        inputs = {}
        for line, age in (('direct', 19), ('cdn', 1)):
            inputs[line] = connections.fetch_connections(line, get=lambda *args: json.dumps(payload(now - age)).encode(), now=now)
        state.ingest(now, inputs)
        initial = state.snapshot(now=now)
        self.assertEqual(initial['generated_at'], now - 19)
        self.assertFalse(initial['stale'])
        self.assertEqual([line['generated_at'] for line in initial['lines']], [now - 19, now - 1])
        later = state.snapshot(now=now + 3)
        self.assertTrue(later['stale'])
        self.assertEqual([line['stale'] for line in later['lines']], [True, False])
        self.assertFalse(state.snapshot(now=now)['stale'], 'snapshot must not mutate stored state')
        state.ingest(now + 5, {'cdn': inputs['cdn']})
        partial = state.snapshot(now=now + 5)
        self.assertEqual(partial['generated_at'], now - 1)
        self.assertIsNone(partial['lines'][0]['generated_at'])
        self.assertTrue(partial['lines'][0]['stale'])
        state.ingest(now + 7, {})
        self.assertEqual(state.snapshot(now=now + 7)['generated_at'], now + 7)
        self.assertFalse(state.snapshot(now=now + 7)['available'])

    def test_malformed_partial_payload_is_unavailable_without_raw_error_leak(self):
        import connections
        good = payload()
        cases = [b'not-json-secret', b'{}', b'[]', b'x' * 1048577,
                 b'{"generated_at":1,"generated_at":2}', json.dumps(payload(client_ip='192.0.2.1:443')).encode()]
        for key, value in [('id', 'secret/token'), ('id', 'a' * 129), ('profile', 'secret\u0000label'),
                           ('profile', 'p' * 65), ('client_ip', 'example.com'), ('client_ip', 'fe80::1%eth0'),
                           ('carrier', 'secret'), ('streams', True), ('bytes_up', -1), ('bytes_down', '123'),
                           ('created_at', 1800000001), ('last_activity_at', float('nan'))]:
            cases.append(json.dumps(payload(**{key: value})).encode())
        for key, value in [('total', True), ('total', 2), ('truncated', 'yes'), ('generated_at', 1799999900),
                           ('generated_at', 1800000010), ('sessions', [good['sessions'][0]] * 501)]:
            candidate = copy.deepcopy(good)
            candidate[key] = value
            cases.append(json.dumps(candidate).encode())
        partial = copy.deepcopy(good)
        partial['total'] = 2
        partial['sessions'].append({**partial['sessions'][0], 'id': 'cd' * 16, 'client_ip': 'secret-host'})
        cases.append(json.dumps(partial).encode())
        duplicate = copy.deepcopy(good)
        duplicate['total'] = 2
        duplicate['sessions'] *= 2
        cases.append(json.dumps(duplicate).encode())
        for raw in cases:
            with self.subTest(raw=raw[:80]):
                result = connections.fetch_connections('direct', get=lambda *args: raw, now=1800000000)
                self.assertEqual(result, {'available': False, 'error': '连接详情暂不可用'})
        def failed(*args):
            raise OSError('secret-path')
        self.assertFalse(connections.fetch_connections('direct', get=failed)['available'])

    def test_connection_state_summarizes_observed_sources_and_prunes_rates(self):
        import connections
        self.assertTrue(hasattr(connections, 'ConnectionState'), 'memory-only connection state is missing')
        state = connections.ConnectionState()
        def sampled(ts, pid=9, up=100, cdn=True):
            inputs = {}
            for line in ('direct', 'cdn'):
                inputs[line] = connections.fetch_connections(line, get=lambda *a: json.dumps(payload(ts, bytes_up=up)).encode(), now=ts)
                inputs[line]['pid'] = pid
            if not cdn:
                inputs['cdn'] = {'available': False, 'error': 'secret'}
            state.ingest(ts, inputs)
            return state.snapshot(now=ts)
        value = sampled(1800000000)
        self.assertEqual(value['summary'], dict(sessions=2, sources=1, direct_sessions=1, cdn_sessions=1))
        self.assertEqual([x['source_kind'] for x in value['items']], ['client', 'cdn_peer'])
        self.assertEqual([x['source_kind'] for x in value['lines']], ['client', 'cdn_peer'])
        self.assertEqual(len({x['id'] for x in value['items']}), 2)
        item = value['items'][0]
        self.assertEqual(set(item), {'id', 'line', 'source_ip', 'source_kind', 'profile', 'carrier', 'created_at',
                         'last_activity_at', 'duration_seconds', 'idle_seconds', 'streams', 'bytes_up', 'bytes_down',
                         'up_bps', 'down_bps', 'pending_bytes'})
        self.assertEqual(item['duration_seconds'], 30)
        self.assertEqual(item['idle_seconds'], 2)
        self.assertIsNone(item['up_bps'])
        self.assertEqual(sampled(1800000005, up=150)['items'][0]['up_bps'], 10)
        self.assertIsNone(sampled(1800000010, pid=10, up=200)['items'][0]['up_bps'])
        self.assertIsNone(sampled(1800000015, pid=10, up=2)['items'][0]['up_bps'])
        self.assertIsNone(sampled(1800000040, pid=10, up=100)['items'][0]['up_bps'])
        partial = sampled(1800000045, pid=10, up=150, cdn=False)
        self.assertTrue(partial['available'])
        self.assertIsNone(partial['summary']['sessions'])
        self.assertEqual(partial['summary']['sources'], 1)
        self.assertIsNone(partial['summary']['cdn_sessions'])
        self.assertEqual(partial['lines'][1]['error'], '连接详情暂不可用')
        self.assertIsNone(sampled(1800000050, pid=10, up=200)['items'][1]['up_bps'])
        self.assertIsNone(sampled(1800000055, pid=None, up=250)['items'][0]['up_bps'])
        self.assertIsNone(sampled(1800000060, pid=None, up=300)['items'][0]['up_bps'])
        self.assertTrue(state.snapshot(now=1800000081)['stale'])
        state.ingest(1800000085, {})
        self.assertEqual(len(state.previous), 0)
        self.assertFalse(state.snapshot(now=1800000085)['available'])
        self.assertIsNone(state.snapshot(now=1800000085)['summary']['sources'])

    def test_collector_updates_connections_independently_in_parallel_and_never_persists_ip(self):
        import tempfile
        import threading
        import time
        from pathlib import Path
        from unittest.mock import patch
        import monitor
        self.assertTrue(hasattr(monitor, 'fetch_connections'), 'collector connection integration missing')
        from test_resilience import sources
        barrier = threading.Barrier(5)
        now = time.time()
        def relay(ident):
            barrier.wait(timeout=2)
            if ident == 'cdn':
                raise OSError('unavailable')
            return sources()['direct']
        def connection(ident):
            barrier.wait(timeout=2)
            if ident == 'direct':
                raise OSError('secret exception')
            return {'available': True, 'data': payload(now, client_ip='2001:db8::1234')}
        def services():
            barrier.wait(timeout=2)
            return [dict(id='tproxy-server-cdn', pid=10)]
        class Reader:
            def read(self):
                raise OSError('proc unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            state = monitor.MetricState(tmp + '/history.sqlite')
            with patch('monitor.fetch_relay', side_effect=relay), patch('monitor.fetch_connections', side_effect=connection), patch('monitor.service_status', side_effect=services):
                start = time.monotonic()
                monitor.collect_once(state, Reader())
                self.assertLess(time.monotonic() - start, 3)
            self.assertTrue(state.snapshot('1h')['lines'][0]['ok'])
            value = state.connections.snapshot()
            self.assertTrue(value['available'])
            self.assertEqual(value['summary']['cdn_sessions'], 1)
            self.assertEqual(value['items'][0]['source_ip'], '2001:db8::1234')
            state.close()
            for file in Path(tmp).iterdir():
                self.assertNotIn(b'2001:db8::1234', file.read_bytes())

    def test_truncation_keeps_real_total_but_sources_only_observed_unique_addresses(self):
        import connections
        data = payload()
        data['sessions'] = [{**data['sessions'][0], 'id': f'{index:032x}'} for index in range(500)]
        data['total'] = 800
        data['truncated'] = True
        fetched = connections.fetch_connections('direct', get=lambda *args: json.dumps(data).encode(), now=1800000000)
        self.assertTrue(fetched['available'])
        state = connections.ConnectionState()
        state.ingest(1800000000, {'direct': fetched})
        result = state.snapshot(now=1800000000)
        self.assertEqual(result['summary']['direct_sessions'], 800)
        self.assertEqual(result['summary']['sources'], 1)
        self.assertEqual(result['lines'][0]['total'], 800)
        self.assertTrue(result['lines'][0]['truncated'])
        self.assertEqual(len(result['items']), 500)
        empty = dict(generated_at=1800000005, total=0, truncated=False, sessions=[])
        fetched = connections.fetch_connections('direct', get=lambda *args: json.dumps(empty).encode(), now=1800000005)
        state.ingest(1800000005, {'direct': fetched, 'cdn': fetched})
        self.assertEqual(state.snapshot(now=1800000005)['summary'], dict(sessions=0, sources=0, direct_sessions=0, cdn_sessions=0))
        self.assertEqual(state.previous, {})

    def test_real_loopback_reader_bounds_connection_payload_and_deadline(self):
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from monitor import local_get
        import connections
        class Handler(BaseHTTPRequestHandler):
            mode = 'normal'
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.mode == 'oversize':
                    raw = b'x' * 1048577
                else:
                    raw = json.dumps(payload(time.time())).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try:
                    if self.mode == 'drip':
                        for byte in raw:
                            self.wfile.write(bytes([byte]))
                            self.wfile.flush()
                            time.sleep(.02)
                    else:
                        self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def get(port, path, limit):
            return local_get(server.server_port, path, limit, deadline_seconds=.2)
        try:
            self.assertTrue(connections.fetch_connections('direct', get=get)['available'])
            Handler.mode = 'oversize'
            self.assertFalse(connections.fetch_connections('direct', get=get)['available'])
            Handler.mode = 'drip'
            start = time.monotonic()
            self.assertFalse(connections.fetch_connections('direct', get=get)['available'])
            self.assertLess(time.monotonic() - start, .7)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
