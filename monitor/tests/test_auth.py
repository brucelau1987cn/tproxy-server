"""All credentials and enrollment seeds here are disposable, isolated test fixtures."""
import base64
import unittest
import tempfile
import json
import http.client
import threading
from pathlib import Path
from http.cookies import SimpleCookie


class AuthHttpTests(unittest.TestCase):
    def setUp(self):
        from auth import AuthStore
        from monitor import MetricState, make_server
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.web = self.root / 'web'
        self.web.mkdir()
        for name, text in [('index.html', 'private-dashboard'), ('auth.html', 'login-page'),
                           ('auth.js', 'auth-script'), ('auth.css', 'auth-style'), ('qr.js', 'qr-script')]:
            (self.web / name).write_text(text)
        self.now = 1800000000
        self.auth_path = self.root / 'private' / 'auth.sqlite'
        self.auth = AuthStore(self.auth_path, setup_token='a' * 64, clock=lambda: self.now, origin='https://proxy.example.com', allowed_origins=('https://cdn.example.com','https://direct.example.com'), cookie_path='/')
        self.state = MetricState(str(self.root / 'history.sqlite'))
        self.state.ingest(self.now, {}, {}, [])
        self.server = make_server(self.state, self.web, port=0, auth=self.auth)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = None
        self.csrf = None

    def tearDown(self):
        if hasattr(self, 'server'):
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()
            self.state.close()
        self.tmp.cleanup()

    def request(self, path, method='GET', data=None, headers=None, update=True):
        h = {}
        if self.cookie:
            h['Cookie'] = self.cookie
        if method == 'POST':
            h.update({'Origin': 'https://proxy.example.com', 'Content-Type': 'application/json',
                      'X-CSRF-Token': self.csrf or ''})
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        body = json.dumps(data if data is not None else {}) if method == 'POST' else None
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        status, response_headers, content = r.status, dict(r.getheaders()), r.read()
        conn.close()
        self.assertEqual(response_headers['Cache-Control'], 'no-store')
        if update and 'Set-Cookie' in response_headers:
            cookie = SimpleCookie(response_headers['Set-Cookie'])
            self.cookie = '; '.join(f'{k}={v.value}' for k, v in cookie.items())
        if response_headers.get('Content-Type', '').startswith('application/json'):
            content = json.loads(content)
            if update and 'csrf' in content:
                self.csrf = content['csrf']
        return status, response_headers, content

    def status(self):
        return self.request('/api/auth/status')[2]

    def begin(self):
        self.status()
        status, _, body = self.request('/api/auth/setup/begin', 'POST', headers={'X-Monitor-Setup': 'a' * 64})
        self.assertEqual(status, 200, body)
        return body

    def test_shared_auth_accepts_only_the_two_https_host_origins(self):
        from auth import AuthStore, AuthError
        with tempfile.TemporaryDirectory() as tmp:
            auth = AuthStore(Path(tmp) / 'auth.sqlite', setup_token='a' * 64,
                             origin='https://cdn.example.com',
                             allowed_origins=('https://direct.example.com',), cookie_path='/' )
            self.assertEqual(auth.allowed_origins, frozenset({'https://cdn.example.com', 'https://direct.example.com'}))
            for origin in ('https://cdn.example.com', 'https://direct.example.com'):
                auth.authorize_origin({'Origin': origin})
            for origin in ('http://cdn.example.com', 'https://evil.example', 'null'):
                with self.assertRaises(AuthError):
                    auth.authorize_origin({'Origin': origin})

    def test_authenticated_cookie_is_shared_at_root_for_both_admin_paths(self):
        from auth import AuthStore
        with tempfile.TemporaryDirectory() as tmp:
            auth = AuthStore(Path(tmp) / 'auth.sqlite', setup_token='a' * 64,
                             origin='https://cdn.example.com',
                             allowed_origins=('https://direct.example.com',), cookie_path='/' )
            _, cookie = auth.status({})
            self.assertIn('Path=/', cookie)
            self.assertNotIn('Path=/legacy-admin/', cookie)

    def test_shared_origin_auth_changes_allowlist_without_resetting_owner(self):
        from auth import AuthStore
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'auth.sqlite'
            auth=AuthStore(path,setup_token='a'*64,origin='https://cdn.example.com',allowed_origins=('https://direct.example.com',),cookie_path='/')
            with auth.transaction() as db:
                db.execute('INSERT INTO owner VALUES(1,?,?)',('A'*32,123))
            existing=AuthStore(path,setup_token=None,origin='https://cdn.example.com',allowed_origins=('https://direct.example.com',),cookie_path='/')
            self.assertEqual(existing.allowed_origins,auth.allowed_origins)
            with existing.transaction() as db:
                self.assertEqual(tuple(db.execute('SELECT secret,last_step FROM owner WHERE id=1').fetchone()),('A'*32,123))


    def test_invalid_origin_allowlist_rejected(self):
        from auth import AuthStore
        with tempfile.TemporaryDirectory() as tmp:
            for index,kw in enumerate(({'allowed_origins':('http://direct.example.com',)}, {'cookie_path':'/admin'})):
                with self.subTest(kw=kw), self.assertRaises(ValueError):
                    AuthStore(Path(tmp)/f'bad-{index}.sqlite',setup_token='a'*64,origin='https://cdn.example.com',**kw)

    def test_connections_private_route_requires_real_totp_session_and_has_no_query(self):
        for path in ('/api/connections', '/api/connections?target=secret', '/api/connections?window=1h'):
            self.assertEqual(self.request(path)[0], 401)
        self.enroll()
        status, headers, body = self.request('/api/connections')
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {'generated_at', 'stale', 'available', 'summary', 'lines', 'items'})
        self.assertFalse(body['available'])
        self.assertEqual(body['items'], [])
        from connections import fetch_connections
        from test_connections import payload
        source = fetch_connections('direct', get=lambda *args: json.dumps(payload(self.now)).encode(), now=self.now)
        self.state.connections.ingest(self.now, {'direct': source})
        status, _, observed = self.request('/api/connections')
        self.assertEqual(status, 200)
        self.assertEqual(observed['items'][0]['source_ip'], '192.0.2.1')
        self.assertIsNone(observed['summary']['cdn_sessions'])
        self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
        for path in ('/api/connections?target=http://evil', '/api/connections?window=1h', '/api/connections?x='):
            self.assertEqual(self.request(path)[0], 400)
        self.assertEqual(self.request('/api/connections', 'POST')[0], 405)
        self.status()
        self.assertEqual(self.request('/api/auth/logout', 'POST')[0], 200)
        self.assertEqual(self.request('/api/connections')[0], 401)

    def test_setup_begin_requires_origin_csrf_cookie_and_proxy_token(self):
        self.status()
        for headers in ({'Origin': None}, {'Origin': 'https://evil.test'},
                        {'Origin': 'https://proxy.example.com/'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'X-CSRF-Token': None}, {'X-CSRF-Token': 'wrong'}, {'Cookie': None},
                        {'X-Monitor-Setup': None}, {'X-Monitor-Setup': 'wrong'},
                        {'X-Monitor-Setup': None, 'X-Forwarded-For': '127.0.0.1'}):
            h = {'X-Monitor-Setup': 'a' * 64, **headers}
            self.assertEqual(self.request('/api/auth/setup/begin', 'POST', headers=h)[0], 403)
        body = self.begin()
        self.assertEqual(set(body), {'secret', 'otpauth_uri'})
        self.assertRegex(body['secret'], r'^[A-Z2-7]{32}$')
        from urllib.parse import urlsplit, parse_qs
        uri = urlsplit(body['otpauth_uri'])
        self.assertEqual(uri.scheme, 'otpauth')
        self.assertEqual(uri.netloc, 'totp')
        self.assertEqual(parse_qs(uri.query)['secret'], [body['secret']])
        self.assertEqual(self.status()['enrolled'], False)

    def enroll(self):
        from auth import totp
        secret = self.begin()['secret']
        status, headers, body = self.request('/api/auth/setup/confirm', 'POST',
            {'code': totp(secret, self.now)}, {'X-Monitor-Setup': 'a' * 64})
        self.assertEqual(status, 200, body)
        return secret, body['recovery_codes']

    def test_confirm_enrolls_rotates_session_and_returns_recovery_codes_only_once(self):
        from auth import totp
        secret = self.begin()['secret']
        pre_cookie, pre_csrf = self.cookie, self.csrf
        data = {'code': totp(secret, self.now)}
        self.assertEqual(self.request('/api/auth/setup/confirm', 'POST', data)[0], 403)
        status, headers, body = self.request('/api/auth/setup/confirm', 'POST', data,
                                            {'X-Monitor-Setup': 'a' * 64})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {'ok', 'recovery_codes'})
        self.assertTrue(body['ok'])
        self.assertEqual(len(body['recovery_codes']), 10)
        self.assertEqual(len(set(body['recovery_codes'])), 10)
        for code in body['recovery_codes']:
            self.assertRegex(code, r'^[a-f0-9]{32}$')
        self.assertNotEqual(self.cookie, pre_cookie)
        self.assertTrue(self.status()['authenticated'])
        self.assertTrue(self.status()['enrolled'])
        self.assertNotEqual(self.csrf, pre_csrf)
        self.assertEqual(self.request('/')[2], b'private-dashboard')
        self.assertEqual(self.request('/api/stats')[0], 200)
        self.assertEqual(self.request('/api/auth/setup/begin', 'POST',
                                     headers={'X-Monitor-Setup': 'a' * 64})[0], 409)
        self.assertEqual(self.request('/api/auth/setup/confirm', 'POST', data,
                                     {'X-Monitor-Setup': 'a' * 64})[0], 409)
        self.assertEqual(self.request('/api/stats', headers={'Cookie': pre_cookie})[0], 401)
        status, _, stats = self.request('/api/stats')
        self.assertNotIn(secret, json.dumps(stats))
        self.assertNotIn(body['recovery_codes'][0], json.dumps(stats))
        # Opaque session identifiers and recovery codes never appear in the DB as plaintext.
        raw = self.auth_path.read_bytes()
        self.assertNotIn(self.cookie.split('=', 1)[1].encode(), raw)
        for code in body['recovery_codes']:
            self.assertNotIn(code.encode(), raw)

    def test_logout_totp_replay_restart_and_fixed_expiry(self):
        from auth import AuthStore, totp
        secret, _ = self.enroll()
        self.status()
        authenticated_cookie = self.cookie
        self.assertEqual(self.request('/api/auth/logout', 'POST')[2], {'ok': True})
        self.assertEqual(self.request('/api/stats', headers={'Cookie': authenticated_cookie})[0], 401)
        self.assertFalse(self.status()['authenticated'])
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now)})[0], 401)
        self.now += 30
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now)})[2], {'ok': True})
        self.assertTrue(self.status()['authenticated'])
        self.auth = AuthStore(self.auth_path, setup_token='a' * 64, clock=lambda: self.now, origin='https://proxy.example.com', allowed_origins=('https://cdn.example.com','https://direct.example.com'), cookie_path='/')
        self.assertTrue(self.auth.authenticated({'Cookie': self.cookie}))
        self.now += 28799
        self.assertTrue(self.status()['authenticated'])
        self.now += 1
        self.assertFalse(self.status()['authenticated'])
        self.assertEqual(self.request('/api/stats')[0], 401)

    def test_recovery_code_is_single_use(self):
        _, codes = self.enroll()
        self.status()
        self.request('/api/auth/logout', 'POST')
        self.status()
        self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': codes[0]})[2], {'ok': True})
        self.assertTrue(self.status()['authenticated'])
        self.request('/api/auth/logout', 'POST')
        self.status()
        self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': codes[0]})[0], 401)
        self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': codes[1]})[0], 200)

    def test_persistent_global_rate_limit_across_sessions_and_mutation_types(self):
        from auth import AuthStore
        self.begin()
        for i in range(10):
            status, _, body = self.request('/api/auth/setup/confirm', 'POST', {'code': 'wrong'},
                                         {'X-Monitor-Setup': 'a' * 64})
            self.assertEqual(status, 401, (i, body))
        # A fresh store and a fresh preauth cookie cannot bypass the global lock.
        self.auth = AuthStore(self.auth_path, setup_token='a' * 64, clock=lambda: self.now, origin='https://proxy.example.com', allowed_origins=('https://cdn.example.com','https://direct.example.com'), cookie_path='/')
        self.cookie = None
        self.status()
        self.assertEqual(self.request('/api/auth/setup/begin', 'POST', headers={'X-Monitor-Setup': 'a' * 64})[0], 429)
        self.now += 301
        _, codes = self.enroll()
        self.status()
        self.request('/api/auth/logout', 'POST')
        self.status()
        for i in range(10):
            self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': 'bad'})[0], 401)
        self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': codes[0]})[0], 429)
        self.now += 301
        self.status()
        self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': codes[0]})[0], 200)

    def test_confirm_revokes_other_preauth_sessions_and_concurrent_confirm_is_single_winner(self):
        from auth import totp
        from concurrent.futures import ThreadPoolExecutor
        secret = self.begin()['secret']
        headers = {'Cookie': self.cookie, 'X-CSRF-Token': self.csrf,
                   'Origin': 'https://proxy.example.com', 'X-Monitor-Setup': 'a' * 64}
        other, _ = self.auth.status({})
        other_status, other_cookie = self.auth.status({})
        with ThreadPoolExecutor(max_workers=2) as pool:
            barrier = threading.Barrier(2)
            def confirm():
                from auth import AuthError
                barrier.wait()
                try:
                    return self.auth.mutate('/api/auth/setup/confirm', headers, {'code': totp(secret, self.now)})[0]
                except AuthError as exc:
                    return {'error': exc.error}
            results = list(pool.map(lambda _: confirm(), range(2)))
        self.assertEqual(sum(r.get('ok', False) for r in results), 1)
        old_status, _ = self.auth.status({'Cookie': other_cookie.split(';')[0]})
        self.assertNotEqual(old_status['csrf'], other_status['csrf'])

    def test_simultaneous_login_totp_and_recovery_have_single_winner(self):
        from auth import totp, AuthError
        from concurrent.futures import ThreadPoolExecutor
        secret, codes = self.enroll()
        self.now += 30
        for data in ({'code': totp(secret, self.now)}, {'recovery_code': codes[0]}):
            headers = []
            for _ in range(2):
                status, cookie = self.auth.status({})
                headers.append({'Origin': 'https://proxy.example.com', 'Cookie': cookie.split(';')[0],
                                'X-CSRF-Token': status['csrf']})
            barrier = threading.Barrier(2)
            def login(h):
                barrier.wait()
                try:
                    return self.auth.mutate('/api/auth/login', h, data)[0]
                except AuthError as exc:
                    return {'error': exc.error}
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(login, headers))
            self.assertEqual(sum(r.get('ok', False) for r in results), 1)

    def raw_request(self, headers, body=b'{}'):
        import socket
        sock = socket.create_connection(('127.0.0.1', self.server.server_port), timeout=2)
        try:
            sock.sendall(b'POST /api/auth/setup/begin HTTP/1.1\r\nHost: localhost\r\n' +
                         f'Cookie: {self.cookie}\r\nOrigin: https://proxy.example.com\r\nX-CSRF-Token: {self.csrf}\r\nX-Monitor-Setup: {"a" * 64}\r\n'.encode() +
                         headers + b'\r\n\r\n' + body)
            sock.shutdown(socket.SHUT_WR)
            response = http.client.HTTPResponse(sock)
            response.begin()
            result = response.status, dict(response.getheaders()), response.read()
            response.close()
            return result
        finally:
            sock.close()

    def test_json_framing_type_and_size_are_rejected_before_mutation(self):
        self.status()
        for headers, body, expected in [
            (b'Content-Length: 2', b'{}', 415),
            (b'Content-Length: 2\r\nContent-Type: text/plain', b'{}', 415),
            (b'Content-Length: 2\r\nContent-Length: 2\r\nContent-Type: application/json', b'{}', 400),
            (b'Content-Length: 2\r\nTransfer-Encoding: chunked\r\nContent-Type: application/json', b'', 400),
            (b'Content-Length: -1\r\nContent-Type: application/json', b'', 400),
            (b'Content-Length: 4097\r\nContent-Type: application/json', b'', 413),
            (b'Content-Type: application/json', b'', 411),
            (b'Content-Length: 2\r\nContent-Type: application/json', b'[]', 400),
            (b'Content-Length: 4\r\nContent-Type: application/json', b'null', 400),
            (b'Content-Length: 3\r\nContent-Type: application/json', b'bad', 400),
            (b'Content-Length: 20\r\nContent-Type: application/json', b'{}', 400),
        ]:
            with self.subTest(headers=headers, body=body):
                status, h, content = self.raw_request(headers, body)
                self.assertEqual(status, expected, content)
                self.assertEqual(h['Cache-Control'], 'no-store')
                self.assertEqual(set(json.loads(content)), {'error'})
                self.assertNotIn('Access-Control-Allow-Origin', h)
        self.assertFalse(self.status()['enrolled'])

    def test_pending_session_expiry_and_wrong_totp_do_not_enroll(self):
        from auth import totp
        secret = self.begin()['secret']
        data = {'code': totp(secret, self.now - 90)}
        self.assertEqual(self.request('/api/auth/setup/confirm', 'POST', data,
                                     {'X-Monitor-Setup': 'a' * 64})[0], 401)
        self.assertFalse(self.status()['enrolled'])
        self.now += 600
        self.status()
        self.assertEqual(self.request('/api/auth/setup/confirm', 'POST', {'code': totp(secret, self.now)},
                                     {'X-Monitor-Setup': 'a' * 64})[0], 400)
        self.assertFalse(self.status()['enrolled'])

    def test_totp_allows_only_one_step_skew_and_records_highest_step(self):
        from auth import totp
        secret, _ = self.enroll()
        self.status()
        self.request('/api/auth/logout', 'POST')
        self.status()
        self.now += 120
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now - 60)})[0], 401)
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now - 30)})[0], 200)
        self.status()
        self.request('/api/auth/logout', 'POST')
        self.status()
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now + 30)})[0], 200)
        self.status()
        self.request('/api/auth/logout', 'POST')
        self.status()
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now)})[0], 401)

    def test_auth_post_has_absolute_request_io_deadline(self):
        import socket
        import time
        self.server.request_deadline = .25
        sock = socket.create_connection(('127.0.0.1', self.server.server_port), timeout=1)
        start = time.monotonic()
        try:
            sock.sendall(b'POST /api/auth/setup/begin HTTP/1.1\r\nHost: local\r\nContent-Type: application/json\r\nContent-Length: 20\r\n\r\n')
            for _ in range(8):
                try:
                    sock.sendall(b' ')
                except OSError:
                    break
                time.sleep(.08)
            self.assertLess(time.monotonic() - start, .6)
        finally:
            sock.close()

    def test_invalid_confirm_shape_and_duplicate_json_fields_are_rejected(self):
        from auth import totp
        secret = self.begin()['secret']
        self.assertEqual(self.request('/api/auth/setup/confirm', 'POST',
            {'code': totp(secret, self.now), 'extra': True}, {'X-Monitor-Setup': 'a' * 64})[0], 400)
        status, _, _ = self.raw_request(b'Content-Length: 19\r\nContent-Type: application/json', b'{"code":1,"code":2}')
        self.assertEqual(status, 400)
        self.assertFalse(self.status()['enrolled'])

    def test_http_db_loss_fails_closed_for_all_private_routes(self):
        self.enroll()
        self.status()
        self.auth_path.unlink()
        from unittest.mock import patch
        with patch('logging.exception'):
            self.assertEqual(self.request('/api/stats')[0], 503)
            self.assertEqual(self.request('/api/connections')[0], 503)
            self.assertEqual(self.request('/')[0], 503)
            self.assertEqual(self.request('/api/auth/status')[0], 503)
            self.assertEqual(self.request('/api/auth/logout', 'POST')[0], 503)
        self.assertFalse(self.auth_path.exists())

    def test_method_errors_are_json_nostore_without_cors(self):
        status, headers, body = self.request('/api/auth/login', 'OPTIONS')
        self.assertEqual(status, 405)
        self.assertEqual(body, {'error': 'method not allowed'})
        self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_unauthenticated_session_churn_is_bounded_without_revoking_login(self):
        self.enroll()
        self.status()
        auth_cookie = self.cookie
        for _ in range(280):
            self.auth.status({})
        with self.auth.transaction() as db:
            count = db.execute('SELECT COUNT(*) FROM sessions WHERE authenticated=0').fetchone()[0]
        self.assertLessEqual(count, 256)
        self.assertTrue(self.auth.authenticated({'Cookie': auth_cookie}))

    def test_auth_mutations_require_origin_csrf_after_enrollment(self):
        self.enroll()
        self.status()
        for path in ('/api/auth/setup/begin', '/api/auth/setup/confirm', '/api/auth/login', '/api/auth/logout'):
            for h in ({'Origin': None}, {'Origin': 'https://evil.test'}, {'Sec-Fetch-Site': 'cross-site'},
                      {'X-CSRF-Token': 'wrong'}, {'Cookie': None}):
                self.assertEqual(self.request(path, 'POST', headers=h)[0], 403)
        self.assertTrue(self.status()['authenticated'])

    def test_arbitrary_method_errors_have_json_nostore(self):
        self.assertEqual(self.request('/api/auth/login', 'TRACE')[0], 405)

    def test_fresh_http_server_uses_persisted_session_and_replay_state_without_setup_token(self):
        from auth import AuthStore, totp
        from monitor import make_server
        secret, codes = self.enroll()
        self.status()
        old_cookie = self.cookie
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.auth = AuthStore(self.auth_path, setup_token=None, clock=lambda: self.now, origin='https://proxy.example.com', allowed_origins=('https://cdn.example.com','https://direct.example.com'), cookie_path='/')
        self.server = make_server(self.state, self.web, port=0, auth=self.auth)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.assertTrue(self.status()['authenticated'])
        self.assertEqual(self.cookie, old_cookie)
        self.request('/api/auth/logout', 'POST')
        self.status()
        self.assertEqual(self.request('/api/auth/login', 'POST', {'code': totp(secret, self.now)})[0], 401)
        self.assertEqual(self.request('/api/auth/login', 'POST', {'recovery_code': codes[0]})[0], 200)
        self.status()
        self.assertEqual(self.request('/api/auth/setup/begin', 'POST', headers={'X-Monitor-Setup': 'a' * 64})[0], 403)

    def test_anonymous_status_cookie_and_private_routes(self):
        status, headers, body = self.request('/api/auth/status')
        self.assertEqual(status, 200)
        self.assertEqual(body, {'enrolled': False, 'authenticated': False, 'csrf': self.csrf})
        self.assertGreaterEqual(len(self.csrf), 43)
        cookie = SimpleCookie(headers['Set-Cookie'])
        value = next(iter(cookie.values()))
        self.assertTrue(value['secure'])
        self.assertTrue(value['httponly'])
        self.assertEqual(value['path'], '/')
        self.assertEqual(value['samesite'], 'Strict')
        self.assertEqual(self.status()['csrf'], self.csrf)
        self.assertEqual(self.request('/')[2], b'login-page')
        self.assertEqual(self.request('/index.html')[2], b'login-page')
        self.assertEqual(self.request('/api/stats')[0], 401)
        for path in ('/auth.html', '/auth.js', '/auth.css', '/qr.js'):
            self.assertEqual(self.request(path)[0], 200)


class StoreConfigTests(unittest.TestCase):
    def test_missing_token_cannot_bootstrap_and_existing_enrollment_works_without_it(self):
        from auth import AuthStore
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'private' / 'auth.sqlite'
            for token in (None, '', 'short', 'g' * 64):
                with self.assertRaises(ValueError):
                    AuthStore(path, setup_token=token)
            self.assertFalse(path.exists())
            store = AuthStore(path, setup_token='a' * 64)
            # A DB initialized but never enrolled must not become a replacement bootstrap.
            with self.assertRaises(ValueError):
                AuthStore(path, setup_token=None)
            with store.transaction() as db:
                db.execute('INSERT INTO owner VALUES(1,?,?)', ('A' * 32, 1))
            AuthStore(path, setup_token=None)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_rejects_corrupt_existing_db_symlinks_and_live_missing_db(self):
        from auth import AuthStore
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'target'
            target.mkdir()
            (root / 'linked').symlink_to(target, target_is_directory=True)
            with self.assertRaises((ValueError, OSError)):
                AuthStore(root / 'linked' / 'auth.sqlite', setup_token='a' * 64)
            self.assertFalse((target / 'auth.sqlite').exists())
            private = root / 'private'
            private.mkdir()
            path = private / 'auth.sqlite'
            path.write_bytes(b'not a sqlite db')
            with self.assertRaises((ValueError, sqlite3.Error)):
                AuthStore(path, setup_token='a' * 64)
            self.assertEqual(path.read_bytes(), b'not a sqlite db')
            path.unlink()
            store = AuthStore(path, setup_token='a' * 64)
            path.unlink()
            with self.assertRaises((ValueError, sqlite3.Error, OSError)):
                store.status({})
            self.assertFalse(path.exists())

    def test_production_main_instantiates_auth_before_server_or_fails_closed(self):
        import monitor
        from unittest.mock import patch
        import os
        with tempfile.TemporaryDirectory() as tmp:
            argv = ['monitor.py', '--state-dir', tmp, '--port', '0']
            with patch('sys.argv', argv), patch.dict(os.environ, {}, clear=True), patch.object(monitor, 'make_server') as server:
                with self.assertRaises(ValueError):
                    monitor.main()
                server.assert_not_called()
            with patch('sys.argv', argv), patch.dict(os.environ, {'TGMON_SETUP_TOKEN': 'a' * 64, 'TGMON_ORIGIN': 'https://test.example'}, clear=True), patch('threading.Thread.start'), patch.object(monitor, 'make_server', side_effect=RuntimeError('test stop')) as server:
                with self.assertRaisesRegex(RuntimeError, 'test stop'):
                    monitor.main()
                self.assertIsNotNone(server.call_args.kwargs['auth'])
                self.assertEqual(server.call_args.kwargs['auth'].origin, 'https://test.example')


class TotpTests(unittest.TestCase):
    def test_rfc6238_sha1_vectors(self):
        from auth import totp
        secret = base64.b32encode(b'12345678901234567890').decode()
        for timestamp, expected in [(59, '94287082'), (1111111109, '07081804'),
                                    (1111111111, '14050471'), (1234567890, '89005924'),
                                    (2000000000, '69279037'), (20000000000, '65353130')]:
            with self.subTest(timestamp=timestamp):
                self.assertEqual(totp(secret, timestamp, digits=8), expected)
                self.assertEqual(totp(secret, timestamp), expected[-6:])
