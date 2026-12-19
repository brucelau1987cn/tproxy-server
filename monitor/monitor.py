"""Read-only Telegram WEB proxy monitor; standard library only."""
import math
import logging
import os
import re
import json
import sqlite3
import threading
import time
from urllib.parse import unquote, urlsplit

ADMIN_PREFIXES = ('/admin', '/legacy-admin')

def _admin_path(raw_path):
    try:
        parsed = urlsplit(raw_path)
        path = parsed.path
        if not path.startswith('/') or '\\\\' in path or any(ord(c) < 32 for c in path):
            return None
        decoded = unquote(path, errors='strict')
        if '%' in decoded or '\\\\' in decoded or any(ord(c) < 32 for c in decoded):
            return None
        prefix = next((p for p in ADMIN_PREFIXES if decoded == p or decoded.startswith(p + '/')), None)
        if prefix is None:
            # These bare routes are bound to loopback only; keep legacy test/internal
            # callers working. Production ingress exposes only /admin and /legacy-admin.
            internal = {'/', '/index.html', '/app.js', '/style.css', '/auth.html', '/auth.js', '/auth.css', '/qr.js', '/session.js', '/keys.js', '/keys.css', '/theme.js', '/theme.css', '/api/auth/status', '/api/auth/login', '/api/auth/logout', '/api/auth/setup/begin', '/api/auth/setup/confirm', '/api/stats', '/api/connections', '/api/keys', '/healthz'}
            return decoded + (('?' + parsed.query) if parsed.query else '') if decoded in internal else None
        suffix = decoded[len(prefix):]
        if suffix in ('', '/'):
            suffix = '/'
        allowed = {'/', '/index.html', '/app.js', '/style.css', '/auth.html', '/auth.js', '/auth.css', '/qr.js', '/session.js', '/keys.js', '/keys.css', '/theme.js', '/theme.css', '/api/auth/status', '/api/auth/login', '/api/auth/logout', '/api/auth/setup/begin', '/api/auth/setup/confirm', '/api/stats', '/api/connections', '/api/keys', '/healthz'}
        if suffix not in allowed:
            return None
        return suffix + (('?' + parsed.query) if parsed.query else '')
    except (ValueError, UnicodeError):
        return None

from datetime import datetime, timezone, timedelta
from connections import ConnectionState, fetch_connections

LINES = (('direct', 'TProxy 直连', 'direct.example.com'), ('cdn', 'CDN 加速', 'cdn.example.com'))
WINDOWS = {'1h': 3600, '6h': 21600, '24h': 86400}

METRICS = frozenset(('sessions_live streams_live backend_dials_in_flight pending_bytes pending_items sessions_created_total sessions_closed_total streams_opened_total streams_rejected_total backend_dial_failures_total bytes_up_total bytes_down_total limit_hits_total').split())


def parse_metrics(raw):
    result = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) != 2 or not parts[0].startswith('tproxy_'):
            continue
        if parts[0][7:] not in METRICS:
            continue
        try:
            value = float(parts[1])
        except ValueError:
            continue
        if math.isfinite(value) and value >= 0:
            result[parts[0]] = int(value)
    return result


class MetricState:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS samples(ts INTEGER PRIMARY KEY, up_bps REAL, down_bps REAL, streams INTEGER, valid INTEGER)')
        self.db.execute('CREATE TABLE IF NOT EXISTS daily(day TEXT PRIMARY KEY, up INTEGER NOT NULL, down INTEGER NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS coverage(day TEXT PRIMARY KEY, started REAL, intervals INTEGER, incomplete INTEGER)')
        self.db.execute('CREATE TABLE IF NOT EXISTS line_samples(line TEXT NOT NULL, ts INTEGER NOT NULL, up_bps REAL, down_bps REAL, streams INTEGER, valid INTEGER, PRIMARY KEY(line,ts))')
        self.previous = {}
        self.connections = ConnectionState()
        self.current = None
        self.started = time.time()

    def ingest(self, ts, inputs, host, services):
        with self.lock:
            lines = []
            deltas = [0, 0]
            observed = 0
            incomplete = False
            day = datetime.fromtimestamp(ts, timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
            required = {'sessions_live', 'streams_live', 'bytes_up_total', 'bytes_down_total', 'pending_bytes', 'streams_rejected_total', 'backend_dial_failures_total', 'limit_hits_total'}
            for ident, name, hostname in LINES:
                source = inputs.get(ident, {})
                m = source.get('metrics') or {}
                ok = not source.get('error') and all('tproxy_' + x in m for x in required)
                line = dict(id=ident, name=name, hostname=hostname, ok=bool(ok), ready=bool(source.get('ready')) if ok else False, error=None if ok else '指标暂不可用', reset=False, uptime_seconds=source.get('uptime_seconds'))
                mapping = {'sessions': 'sessions_live', 'streams': 'streams_live', 'up_total': 'bytes_up_total', 'down_total': 'bytes_down_total', 'pending_bytes': 'pending_bytes', 'sessions_created': 'sessions_created_total', 'streams_opened': 'streams_opened_total'}
                for key, metric in mapping.items():
                    line[key] = m.get('tproxy_' + metric) if ok else None
                line['errors_total'] = sum(m['tproxy_' + x] for x in ('streams_rejected_total', 'backend_dial_failures_total', 'limit_hits_total')) if ok else None
                line['up_bps'] = line['down_bps'] = None
                old = self.previous.get(ident)
                if ok:
                    if old:
                        dt = ts - old['ts']
                        reset = source.get('pid') != old['pid'] or line['up_total'] < old['up'] or line['down_total'] < old['down']
                        line['reset'] = reset
                        pid_known = type(source.get('pid')) is int and source['pid'] > 0
                        if not reset and pid_known and 0 < dt <= 20:
                            up, down = line['up_total'] - old['up'], line['down_total'] - old['down']
                            line['up_bps'], line['down_bps'] = up / dt, down / dt
                            old_day = datetime.fromtimestamp(old['ts'], timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
                            if old_day == day:
                                deltas[0] += up
                                deltas[1] += down
                                observed += 1
                            else:
                                incomplete = True
                        else:
                            incomplete = True
                    else:
                        incomplete = True
                    self.previous[ident] = {'ts': ts, 'pid': source.get('pid'), 'up': line['up_total'], 'down': line['down_total']}
                else:
                    self.previous.pop(ident, None)
                    incomplete = True
                lines.append(line)
                self.db.execute('INSERT OR REPLACE INTO line_samples VALUES(?,?,?,?,?,?)', (ident, int(ts), line['up_bps'], line['down_bps'], line['streams'], int(line['ok'] and line['ready'] and line['up_bps'] is not None)))
            def aggregate(key):
                values = [x[key] for x in lines]
                return sum(values) if all(x is not None for x in values) else None
            summary = {key: aggregate(key) for key in ('sessions', 'streams', 'up_bps', 'down_bps', 'up_total', 'down_total', 'errors_total', 'pending_bytes')}
            summary['health'] = 'ok' if all(x['ok'] and x['ready'] for x in lines) else 'degraded'
            day = datetime.fromtimestamp(ts, timezone(timedelta(hours=8))).strftime('%Y-%m-%d')
            self.db.execute('INSERT INTO daily(day,up,down) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET up=up+excluded.up,down=down+excluded.down', (day, *deltas))
            today = self.db.execute('SELECT up,down FROM daily WHERE day=?', (day,)).fetchone()
            self.db.execute('INSERT INTO coverage VALUES(?,?,?,?) ON CONFLICT(day) DO UPDATE SET intervals=intervals+excluded.intervals,incomplete=MAX(incomplete,excluded.incomplete)', (day, ts, observed, int(incomplete)))
            cover = self.db.execute('SELECT started,intervals,incomplete FROM coverage WHERE day=?',(day,)).fetchone()
            summary['today_up'], summary['today_down'] = today if cover[1] else (None, None)
            summary['coverage_started_at'] = cover[0]
            summary['today_incomplete'] = bool(cover[2])
            valid = summary['health'] == 'ok' and summary['up_bps'] is not None
            self.db.execute('INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?)', (int(ts), summary['up_bps'], summary['down_bps'], summary['streams'], int(valid)))
            self.db.execute('DELETE FROM samples WHERE ts < ?', (ts - 86400,))
            self.db.execute('DELETE FROM line_samples WHERE ts < ?', (ts - 86400,))
            self.db.execute('DELETE FROM daily WHERE day < ?', ((datetime.fromtimestamp(ts, timezone(timedelta(hours=8))) - timedelta(days=29)).strftime('%Y-%m-%d'),))
            self.db.execute('DELETE FROM coverage WHERE day NOT IN (SELECT day FROM daily)')
            self.db.commit()
            self.current = dict(generated_at=ts, started_at=self.started, interval_seconds=5, summary=summary, lines=lines, host=host, services=services)

    def history(self, window, now, line=None):
        if window not in WINDOWS:
            raise ValueError('invalid window')
        if line is not None and line not in ('direct', 'cdn'):
            raise ValueError('invalid line')
        with self.lock:
            # Bounded numeric buckets, never interpolate missing or unavailable data.
            step = max(5, WINDOWS[window] // 240)
            table = 'samples' if line is None else 'line_samples'
            where = '' if line is None else ' AND line=?'
            args = (step, step, now-WINDOWS[window]) + (() if line is None else (line,))
            rows = self.db.execute(f'SELECT CAST(ts / ? AS INTEGER)*? AS bucket, AVG(up_bps), AVG(down_bps), MAX(streams), MIN(valid) FROM {table} WHERE ts>=?{where} GROUP BY bucket ORDER BY bucket', args).fetchall()
            points = []
            for row in rows:
                if line is not None and points:
                    for ts in range(points[-1]['ts'] + step, row[0], step):
                        points.append(dict(ts=ts, up_bps=None, down_bps=None, streams=None, valid=False))
                # AVG ignores NULLs; never present a partial invalid bucket as a known rate.
                known = line is None or bool(row[4])
                points.append(dict(ts=row[0], up_bps=row[1] if known else None, down_bps=row[2] if known else None, streams=row[3], valid=bool(row[4])))
            return points

    def snapshot(self, window):
        if window not in WINDOWS:
            raise ValueError('invalid window')
        with self.lock:
            if self.current is None:
                return None
            value = json.loads(json.dumps(self.current))
            value['last_success_at'] = value['generated_at']
            value['stale'] = time.time() - value['generated_at'] > 20
            if value['stale']:
                value['summary']['health'] = 'degraded'
            value['history'] = {'window': window, 'points': self.history(window, time.time())}
            value['history']['lines'] = {ident: {'points': self.history(window, time.time(), line=ident)} for ident, _, _ in LINES}
            days = self.db.execute('SELECT d.day,d.up,d.down,c.started,c.intervals,c.incomplete FROM daily d LEFT JOIN coverage c ON c.day=d.day ORDER BY d.day').fetchall()
            value['daily'] = dict(timezone='Asia/Shanghai', coverage='observed', retention_days=30, days=[dict(day=r[0], up=r[1] if r[4] else None, down=r[2] if r[4] else None, started_at=r[3], intervals=r[4] or 0, incomplete=bool(r[5]) if r[5] is not None else True) for r in days])
            return value

    def close(self):
        self.db.close()


def make_server(state, web, port=8084, auth=None, keys=None):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlsplit, parse_qs
    files = {'/': ('index.html', 'text/html; charset=utf-8'), '/index.html': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}

    for name in ('auth.html', 'auth.js', 'auth.css', 'qr.js', 'session.js', 'keys.js', 'theme.js', 'theme.css', 'keys.css'):
        files['/' + name] = (name, 'text/html; charset=utf-8' if name.endswith('.html') else 'text/css; charset=utf-8' if name.endswith('.css') else 'text/javascript; charset=utf-8')

    class Handler(BaseHTTPRequestHandler):
        server_version = 'Monitor'
        sys_version = ''

        def log_message(self, *_):
            pass

        def send_error(self, code, message=None, explain=None):
            # Never reflect request text, methods or malformed headers into errors.
            self.send(405 if code == 501 else code, b'{"error":"method not allowed"}' if code == 501 else b'{"error":"invalid request"}')

        def handle(self):
            # A socket inactivity timeout alone is defeated by a slow byte drip.
            import socket
            def expire():
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            timer = threading.Timer(self.server.request_deadline, expire)
            timer.daemon = True
            timer.start()
            try:
                super().handle()
            except OSError:
                pass
            finally:
                timer.cancel()

        def send(self, code, body, mime='application/json; charset=utf-8', cookie=None):
            self.send_response(code)
            self.send_header('Content-Type', mime)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Robots-Tag', 'noindex, nofollow')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def do_GET(self):
            try:
                url = urlsplit(self.path)
                routed = _admin_path(self.path)
                if routed is None:
                    return self.send(404, b'{"error":"not found"}')
                url = urlsplit(routed)
                args = parse_qs(url.query, keep_blank_values=True)
                if url.path == '/healthz' and not args:
                    self.send(200, b'{"ok":true}')
                elif auth is not None and url.path == '/api/auth/status' and not args:
                    value, cookie = auth.status(self.headers)
                    self.send(200, json.dumps(value).encode(), cookie=cookie)
                elif url.path == '/api/keys':
                    if auth is None or not auth.authenticated(self.headers):
                        return self.send(401, b'{"error":"authentication required"}')
                    if url.query:
                        return self.send(400, b'{"error":"bad query"}')
                    if self.server.keys is None:
                        return self.send(503, b'{"error":"unavailable"}')
                    self.send(200,json.dumps(self.server.keys.snapshot()).encode())
                elif url.path == '/api/connections':
                    if auth is None or not auth.authenticated(self.headers):
                        self.send(401, b'{"error":"authentication required"}')
                        return
                    if url.query:
                        self.send(400, b'{"error":"bad query"}')
                        return
                    value = state.connections.snapshot()
                    self.send(200, json.dumps(value, allow_nan=False).encode())
                elif url.path == '/api/stats':
                    if auth is not None and not auth.authenticated(self.headers):
                        self.send(401, b'{"error":"authentication required"}')
                        return
                    if set(args) - {'window'} or len(args.get('window', ['1h'])) != 1:
                        self.send(400, b'{"error":"bad query"}')
                        return
                    window = args.get('window', ['1h'])[0]
                    if window not in WINDOWS:
                        self.send(400, b'{"error":"bad window"}')
                        return
                    value = state.snapshot(window)
                    self.send(200 if value else 503, json.dumps(value or {'error': 'collecting'}, allow_nan=False).encode())
                elif url.path in files and not args:
                    name, mime = files[url.path]
                    if auth is not None and url.path in ('/', '/index.html') and not auth.authenticated(self.headers):
                        name = 'auth.html'
                    self.send(200, (web / name).read_bytes(), mime)
                else:
                    self.send(404, b'{"error":"not found"}')
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                logging.exception('request failed')
                self.send(503, b'{"error":"temporarily unavailable"}')

        do_HEAD = do_GET

        def denied(self):
            self.send(405, b'{"error":"read only"}')
        def do_POST(self):
            from auth import AuthError
            routed = _admin_path(self.path)
            if auth is None or routed is None or not (routed.startswith('/api/auth/') or routed=='/api/keys'):
                if auth is not None and routed == '/api/keys':
                    return self.send(401,b'{"error":"authentication required"}')
                return self.denied()
            self.path = routed
            try:
                lengths = self.headers.get_all('Content-Length', [])
                if self.headers.get_all('Transfer-Encoding') or len(lengths) > 1:
                    raise AuthError(400, 'invalid request')
                if not lengths:
                    raise AuthError(411, 'length required')
                if not re.fullmatch(r'[0-9]{1,8}', lengths[0]):
                    raise AuthError(400, 'invalid request')
                length = int(lengths[0])
                if length > 4096:
                    raise AuthError(413, 'request too large')
                types = self.headers.get_all('Content-Type', [])
                if len(types) != 1 or types[0].split(';')[0].strip().lower() != 'application/json':
                    raise AuthError(415, 'json required')
                for name in ('Origin', 'X-CSRF-Token', 'Cookie', 'X-Monitor-Setup', 'Sec-Fetch-Site'):
                    if len(self.headers.get_all(name, [])) > 1:
                        raise AuthError(400, 'invalid request')
                def unique_object(pairs):
                    value = {}
                    for key, item in pairs:
                        if key in value:
                            raise ValueError('duplicate JSON field')
                        value[key] = item
                    return value
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise AuthError(400, 'invalid request')
                data = json.loads(raw, object_pairs_hook=unique_object)
                if not isinstance(data, dict):
                    raise AuthError(400, 'invalid request')
                if self.path=='/api/keys':
                    auth.authorize_change(self.headers)
                    if self.server.keys is None:
                        raise AuthError(503,'unavailable')
                    value,cookie=self.server.keys.change(data),None
                else:
                    value, cookie = auth.mutate(self.path, self.headers, data)
                self.send(200, json.dumps(value).encode(), cookie=cookie)
            except AuthError as exc:
                self.send(exc.status, json.dumps({'error': exc.error}).encode())
            except (ValueError, UnicodeError):
                self.send(400, b'{"error":"invalid request"}')
            except Exception:
                self.send(503, b'{"error":"temporarily unavailable"}')

        do_DELETE = do_PUT = do_PATCH = denied

        def do_OPTIONS(self):
            self.send(405, b'{"error":"method not allowed"}')

    class BoundedServer(ThreadingHTTPServer):
        request_deadline = 5
        slots = threading.BoundedSemaphore(12)

        def get_request(self):
            conn, addr = super().get_request()
            conn.settimeout(5)
            return conn, addr

        def process_request(self, request, client_address):
            if not self.slots.acquire(blocking=False):
                request.close()
                return
            try:
                super().process_request(request, client_address)
            except Exception:
                self.slots.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    server = BoundedServer(('127.0.0.1', port), Handler)
    server.keys = keys
    server.daemon_threads = True
    return server


class HostReader:
    def __init__(self, proc=None, name='proxy-host'):
        from pathlib import Path
        self.name=name
        self.proc = proc or Path('/proc')
        self.previous = None

    def read(self):
        import shutil
        values = [int(x) for x in (self.proc/'stat').read_text().splitlines()[0].split()[1:9]]
        total, idle = sum(values), values[3]+values[4]
        cpu = None
        if self.previous:
            delta = total-self.previous[0]
            if delta > 0:
                cpu = round(max(0, min(100, (1-(idle-self.previous[1])/delta)*100)), 1)
        self.previous = total, idle
        mem = {}
        for line in (self.proc/'meminfo').read_text().splitlines():
            key, value = line.split(':',1)
            mem[key] = int(value.split()[0])*1024
        disk = shutil.disk_usage('/')
        return dict(name=self.name, cpu_percent=cpu, mem_used=mem['MemTotal']-mem['MemAvailable'], mem_total=mem['MemTotal'], disk_used=disk.used, disk_total=disk.total, load1=float((self.proc/'loadavg').read_text().split()[0]), uptime_seconds=int(float((self.proc/'uptime').read_text().split()[0])))


DIRECT_UNIT = os.environ.get('TGMON_DIRECT_SERVICE', 'tproxy-relay@direct')
CDN_UNIT = os.environ.get('TGMON_CDN_SERVICE', 'tproxy-relay@cdn')
SERVICES = ('caddy', 'mtproxy', DIRECT_UNIT, CDN_UNIT)


def service_status(run=None, uptime=None):
    import subprocess
    run = run or subprocess.run
    if uptime is None:
        from pathlib import Path
        uptime = float(Path('/proc/uptime').read_text().split()[0])
    try:
        result = run(['systemctl', 'show', *SERVICES, '-p', 'Id', '-p', 'ActiveState', '-p', 'MainPID', '-p', 'NRestarts', '-p', 'ExecMainStartTimestampMonotonic'], capture_output=True, text=True, timeout=2, check=False)
    except (subprocess.TimeoutExpired, OSError):
        result = None
    if result is None or result.returncode:
        return [dict(id=s, status='unknown', pid=None, restarts=None, uptime_seconds=None) for s in SERVICES]
    services = []
    for block in result.stdout.strip().split('\n\n'):
        data = dict(l.split('=',1) for l in block.splitlines() if '=' in l)
        ident = data.get('Id','').removesuffix('.service')
        if ident not in SERVICES:
            continue
        pid = int(data.get('MainPID') or 0)
        started = int(data.get('ExecMainStartTimestampMonotonic') or 0)/1000000
        services.append(dict(id=ident, status=data.get('ActiveState','unknown'), pid=pid, restarts=int(data.get('NRestarts') or 0), uptime_seconds=int(max(0,uptime-started)) if pid and started else None))
    return services


def local_get(port, path, limit, deadline_seconds=1.2):
    import socket
    import http.client
    start = time.monotonic()
    sock = socket.create_connection(('127.0.0.1', port), timeout=deadline_seconds)
    def expire():
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    timer = threading.Timer(max(.001, deadline_seconds-(time.monotonic()-start)), expire)
    timer.daemon = True
    timer.start()
    response = None
    try:
        sock.sendall(f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n'.encode())
        response = http.client.HTTPResponse(sock)
        response.begin()
        body = response.read(limit+1)
        if time.monotonic()-start >= deadline_seconds:
            raise TimeoutError('collection deadline')
        if response.status != 200 or len(body)>limit:
            raise ValueError('invalid metric response')
        return body
    finally:
        timer.cancel()
        if response is not None:
            response.close()
        sock.close()


def fetch_relay(ident, get=None):
    get = get or local_get
    port = {'direct': int(os.environ.get('TGMON_DIRECT_ADMIN_PORT','8086')), 'cdn': int(os.environ.get('TGMON_CDN_ADMIN_PORT','8088'))}[ident]
    try:
        metrics = parse_metrics(get(port, '/metrics', 65536).decode())
    except Exception:
        return {'error': '指标暂不可用', 'ready': False}
    try:
        ready = get(port, '/readyz', 100).strip() == b'ready'
    except Exception:
        ready = False
    return {'metrics': metrics, 'ready': ready}


def collect_once(state, host_reader):
    from concurrent.futures import ThreadPoolExecutor
    def result(future, fallback):
        try:
            return future.result()
        except Exception:
            return fallback
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {ident: pool.submit(fetch_relay, ident) for ident,_,_ in LINES}
        connections = {ident: pool.submit(fetch_connections, ident) for ident,_,_ in LINES}
        sf = pool.submit(service_status)
        inputs = {ident: result(f, {'error': '指标暂不可用', 'ready': False}) for ident,f in futures.items()}
        connection_inputs = {ident: result(f, {'available': False, 'error': '连接详情暂不可用'}) for ident,f in connections.items()}
        services = result(sf, [dict(id=s, status='unknown', pid=None, restarts=None, uptime_seconds=None) for s in SERVICES])
    byid = {s['id']: s for s in services}
    for ident, unit in (('direct',DIRECT_UNIT), ('cdn',CDN_UNIT)):
        inputs[ident].update(pid=byid.get(unit,{}).get('pid'), uptime_seconds=byid.get(unit,{}).get('uptime_seconds'))
        connection_inputs[ident]['pid'] = byid.get(unit,{}).get('pid')
    ts = time.time()
    state.connections.ingest(ts, connection_inputs)
    try:
        host = host_reader.read()
        host['ok'] = True
    except (OSError, ValueError, KeyError):
        host = dict(name='proxy-host', ok=False, cpu_percent=None, mem_used=None, mem_total=None, disk_used=None, disk_total=None, load1=None, uptime_seconds=None)
    state.ingest(ts, inputs, host, services)


def main():
    import argparse
    import signal
    from pathlib import Path
    parser = argparse.ArgumentParser()
    parser.add_argument('--state-dir', default='/var/lib/tgproxy-monitor')
    parser.add_argument('--port', type=int, default=8084)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    import os
    from auth import AuthStore
    root = Path(args.state_dir)
    origin=os.environ.get('TGMON_ORIGIN','https://cdn.example.com')
    allowed_origins=tuple(x for x in os.environ.get('TGMON_ALLOWED_ORIGINS','https://direct.example.com').split(',') if x)
    cookie_path=os.environ.get('TGMON_COOKIE_PATH','/admin/')
    setup_origins=tuple(x for x in os.environ.get('TGMON_ALLOWED_SETUP_ORIGINS',origin).split(',') if x)
    auth = AuthStore(root / 'auth.sqlite', setup_token=os.environ.get('TGMON_SETUP_TOKEN'),
                     origin=origin, allowed_origins=allowed_origins,cookie_path=cookie_path,allowed_setup_origins=setup_origins)
    state = MetricState(str(root/'history.sqlite'))
    keys=None
    if os.environ.get('TPROXY_ACCESS_FILE'):
        from keys import KeyStore
        inventory=Path(os.environ['CREDENTIALS_DIRECTORY'])/'inventory.json'
        keys=KeyStore(root/'access.sqlite',Path(os.environ['TPROXY_ACCESS_FILE']),json.loads(inventory.read_bytes()),local_get)
    stop = threading.Event()
    reader = HostReader(name='proxy-host')
    def sampler():
        while not stop.is_set():
            start = time.monotonic()
            try:
                collect_once(state, reader)
                if keys is not None:
                    keys.snapshot()
            except Exception:
                logging.exception('metric collection failed')
            stop.wait(max(.2,5-(time.monotonic()-start)))
    worker = threading.Thread(target=sampler,daemon=True)
    worker.start()
    server = make_server(state, Path(__file__).parent/'web', args.port, auth=auth, keys=keys)
    def halt(*_):
        stop.set()
        threading.Thread(target=server.shutdown,daemon=True).start()
    signal.signal(signal.SIGTERM,halt)
    signal.signal(signal.SIGINT,halt)
    logging.info('TProxy listening on loopback port %d', args.port)
    try:
        server.serve_forever()
    finally:
        stop.set()
        worker.join(timeout=6)
        server.server_close()
        state.close()


if __name__ == '__main__':
    main()
