import unittest
import tempfile
import threading
import http.client
from pathlib import Path


class HttpTests(unittest.TestCase):
    def test_only_allowlisted_readonly_routes_and_nostore(self):
        from monitor import MetricState, make_server
        with tempfile.TemporaryDirectory() as tmp:
            web = Path(tmp) / 'web'
            web.mkdir()
            (web / 'index.html').write_text('test-page')
            state = MetricState(str(Path(tmp) / 'history.sqlite'))
            state.ingest(1800000000, {}, {}, [])
            server = make_server(state, web, port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def request(path, method='GET'):
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
                conn.request(method, path)
                r = conn.getresponse()
                result = r.status, dict(r.getheaders()), r.read()
                conn.close()
                return result
            try:
                self.assertEqual(request('/')[2], b'test-page')
                status, headers, body = request('/api/stats?window=1h')
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertIn(b'"health": "degraded"', body)
                for path in ('/../../etc/passwd', '/monitor.py', '/api/stats?window=evil', '/api/stats?target=http://evil', '/api/stats?window=1h&window=6h'):
                    self.assertIn(request(path)[0], (400, 404))
                self.assertEqual(request('/api/stats', 'POST')[0], 405)
                self.assertEqual(request('/api/stats', 'DELETE')[0], 405)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
                state.close()


if __name__ == '__main__':
    unittest.main()
