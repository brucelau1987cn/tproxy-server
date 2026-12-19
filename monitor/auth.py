"""Local single-owner TOTP authentication. Standard library only."""
import base64
import hashlib
import hmac
import struct
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager
from http.cookies import SimpleCookie
from pathlib import Path


COOKIE = '__Secure-tgmon'


class AuthError(Exception):
    def __init__(self, status, error):
        self.status, self.error = status, error
        super().__init__(error)


def token_hash(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()


class AuthStore:
    """One owner; use an independent SQLite database in a private state directory.

    Constructor: AuthStore(path, setup_token, origin='https://proxy.example.com', clock=None).
    No production seed is generated until the explicitly gated setup/begin request.
    """
    def __init__(self, path, setup_token, origin='https://proxy.example.com', clock=None, allowed_origins=None, cookie_path='/legacy-admin/', allowed_setup_origins=None):
        if not path or not Path(path).is_absolute() or str(path) == ':memory:':
            raise ValueError('absolute auth database path required')
        self.path = Path(path)
        if self.path.name in ('history.sqlite', 'history.sqlite3'):
            raise ValueError('separate auth database required')
        if setup_token is not None and (not isinstance(setup_token, str) or not re.fullmatch(r'[a-f0-9]{64}', setup_token)):
            raise ValueError('invalid setup token configuration')
        if self.path.exists() is False and setup_token is None:
            raise ValueError('setup token required for initial enrollment')
        for entry in (self.path, *self.path.parents):
            if entry.is_symlink():
                raise ValueError('symlink auth database paths forbidden')
        self.setup_token = setup_token
        self.origin = origin
        from urllib.parse import urlsplit
        def valid_origin(value):
            parsed = urlsplit(value)
            return (parsed.scheme == 'https' and bool(parsed.hostname) and parsed.username is None
                    and parsed.password is None and parsed.path == '' and parsed.query == '' and parsed.fragment == ''
                    and parsed.port is None)
        extra = tuple(allowed_origins or ())
        if not valid_origin(origin) or any(not valid_origin(value) for value in extra):
            raise ValueError('invalid origin configuration')
        self.allowed_origins = frozenset((origin, *extra))
        setup_extra = tuple(allowed_setup_origins or ())
        if any(not valid_origin(value) for value in setup_extra):
            raise ValueError('invalid setup origin configuration')
        self.allowed_setup_origins = frozenset((origin, *setup_extra))
        if not isinstance(cookie_path, str) or not cookie_path.startswith('/') or not cookie_path.endswith('/') or ';' in cookie_path or chr(13) in cookie_path or chr(10) in cookie_path:
            raise ValueError('invalid cookie path')
        self.cookie_path = cookie_path
        self.clock = clock or time.time
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        new = not self.path.exists()
        fd = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if new else 0), 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            os.close(fd)
            raise ValueError('invalid auth database file')
        os.fchmod(fd, 0o600)
        self.identity = (info.st_dev, info.st_ino)
        os.close(fd)
        with self.transaction() as db:
            if not new:
                if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA user_version').fetchone()[0] != 1:
                    raise ValueError('invalid auth database')
                for table, columns in {'sessions': 'hash,csrf,authenticated,expires', 'owner': 'id,secret,last_step',
                                       'pending': 'session,secret,expires', 'recovery': 'hash', 'failures': 'ts'}.items():
                    db.execute(f'SELECT {columns} FROM {table} LIMIT 0')
                if setup_token is None and not db.execute('SELECT 1 FROM owner WHERE id=1').fetchone():
                    raise ValueError('setup token required for initial enrollment')
                return
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE IF NOT EXISTS sessions (hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, authenticated INTEGER NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK(id=1), secret TEXT NOT NULL, last_step INTEGER NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS pending (session TEXT PRIMARY KEY, secret TEXT NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS recovery (hash TEXT PRIMARY KEY)')
            db.execute('CREATE TABLE IF NOT EXISTS failures (ts REAL NOT NULL)')

    @contextmanager
    def transaction(self):
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != self.identity:
            raise ValueError('auth database changed')
        db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=3, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except AuthError:
            # Rejected credentials must retain the failure counter under the same lock.
            db.commit()
            raise
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _session(self, db, headers):
        try:
            cookie = SimpleCookie(headers.get('Cookie', ''))
            value = cookie[COOKIE].value
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}', value):
                return None
            return db.execute('SELECT * FROM sessions WHERE hash=? AND expires>?',
                              (token_hash(value), self.clock())).fetchone()
        except (KeyError, ValueError):
            return None

    def authenticated(self, headers):
        with self.transaction() as db:
            session = self._session(db, headers)
            return bool(session and session['authenticated'])

    def authorize_origin(self, headers):
        if headers.get('Origin') not in self.allowed_origins or headers.get('Sec-Fetch-Site') == 'cross-site':
            raise AuthError(403, 'forbidden')

    def authorize_change(self, headers):
        self.authorize_origin(headers)
        with self.transaction() as db:
            session = self._session(db, headers)
            if not session or not session['authenticated']:
                raise AuthError(401, 'authentication required')
            if not hmac.compare_digest(headers.get('X-CSRF-Token', '').encode(),session['csrf'].encode()):
                raise AuthError(403, 'forbidden')

    def _new_session(self, db, authenticated=False):
        value, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        lifetime = 28800 if authenticated else 600
        db.execute('DELETE FROM sessions WHERE expires<=?', (self.clock(),))
        if not authenticated:
            # Anonymous churn cannot evict authenticated owner sessions.
            db.execute('DELETE FROM sessions WHERE hash IN (SELECT hash FROM sessions WHERE authenticated=0 ORDER BY expires DESC LIMIT -1 OFFSET 255)')
        db.execute('DELETE FROM pending WHERE expires<=? OR session NOT IN (SELECT hash FROM sessions)', (self.clock(),))
        db.execute('INSERT INTO sessions VALUES(?,?,?,?)',
                   (token_hash(value), csrf, int(authenticated), self.clock() + lifetime))
        return csrf, f'{COOKIE}={value}; Path={self.cookie_path}; Secure; HttpOnly; SameSite=Strict; Max-Age={lifetime}'

    def _matching_step(self, secret, code, last_step):
        if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code):
            return None
        current = int(self.clock()) // 30
        matches = [step for step in (current - 1, current, current + 1)
                   if step > last_step and hmac.compare_digest(totp(secret, step * 30), code)]
        return max(matches) if matches else None

    def _upgrade(self, db, session):
        db.execute('DELETE FROM sessions WHERE hash=?', (session['hash'],))
        _, cookie = self._new_session(db, authenticated=True)
        return cookie

    def mutate(self, path, headers, data):
        if path in ('/api/auth/setup/begin', '/api/auth/setup/confirm') and headers.get('Origin') not in self.allowed_setup_origins:
            raise AuthError(403, 'forbidden')
        self.authorize_origin(headers)
        with self.transaction() as db:
            session = self._session(db, headers)
            csrf = headers.get('X-CSRF-Token', '')
            if not session or not hmac.compare_digest(csrf.encode(), session['csrf'].encode()):
                raise AuthError(403, 'forbidden')
            if path != '/api/auth/logout':
                db.execute('DELETE FROM failures WHERE ts<=?', (self.clock() - 300,))
                if db.execute('SELECT COUNT(*) FROM failures').fetchone()[0] >= 10:
                    raise AuthError(429, 'too many attempts')
            if path in ('/api/auth/setup/begin', '/api/auth/setup/confirm'):
                setup = headers.get('X-Monitor-Setup', '')
                if not self.setup_token or not hmac.compare_digest(setup.encode(), self.setup_token.encode()):
                    raise AuthError(403, 'forbidden')
                if db.execute('SELECT 1 FROM owner').fetchone():
                    raise AuthError(409, 'already enrolled')
                if path.endswith('/confirm'):
                    if set(data) != {'code'}:
                        raise AuthError(400, 'invalid request')
                    pending = db.execute('SELECT * FROM pending WHERE session=? AND expires>?',
                                         (session['hash'], self.clock())).fetchone()
                    if not pending:
                        raise AuthError(400, 'setup expired')
                    step = self._matching_step(pending['secret'], data.get('code'), -1)
                    if step is None:
                        db.execute('INSERT INTO failures VALUES(?)', (self.clock(),))
                        raise AuthError(401, 'invalid code')
                    db.execute('INSERT INTO owner VALUES(1,?,?)', (pending['secret'], step))
                    codes = [secrets.token_hex(16) for _ in range(10)]
                    db.executemany('INSERT INTO recovery VALUES(?)', [(token_hash(c),) for c in codes])
                    db.execute('DELETE FROM pending')
                    db.execute('DELETE FROM sessions')
                    cookie = self._upgrade(db, session)
                    return dict(ok=True, recovery_codes=codes), cookie
                if data != {}:
                    raise AuthError(400, 'invalid request')
                secret = base64.b32encode(secrets.token_bytes(20)).decode()
                db.execute('DELETE FROM pending WHERE expires<=?', (self.clock(),))
                db.execute('INSERT OR REPLACE INTO pending VALUES(?,?,?)',
                           (session['hash'], secret, self.clock() + 600))
                from urllib.parse import urlencode
                uri = 'otpauth://totp/TProxy:Owner?' + urlencode(dict(secret=secret, issuer='TProxy', algorithm='SHA1', digits=6, period=30))
                return dict(secret=secret, otpauth_uri=uri), None
            if path == '/api/auth/logout':
                if data != {}:
                    raise AuthError(400, 'invalid request')
                db.execute('DELETE FROM sessions WHERE hash=?', (session['hash'],))
                db.execute('DELETE FROM pending WHERE session=?', (session['hash'],))
                return dict(ok=True), f'{COOKIE}=; Path={self.cookie_path}; Secure; HttpOnly; SameSite=Strict; Max-Age=0'
            if path == '/api/auth/login':
                owner = db.execute('SELECT * FROM owner WHERE id=1').fetchone()
                if not owner:
                    raise AuthError(409, 'not enrolled')
                valid = False
                if set(data) == {'code'}:
                    step = self._matching_step(owner['secret'], data['code'], owner['last_step'])
                    if step is not None:
                        db.execute('UPDATE owner SET last_step=? WHERE id=1', (step,))
                        valid = True
                elif set(data) == {'recovery_code'}:
                    code = data['recovery_code']
                    if isinstance(code, str) and re.fullmatch(r'[a-f0-9]{32}', code):
                        valid = db.execute('DELETE FROM recovery WHERE hash=?', (token_hash(code),)).rowcount == 1
                if not valid:
                    db.execute('INSERT INTO failures VALUES(?)', (self.clock(),))
                    raise AuthError(401, 'invalid code')
                return dict(ok=True), self._upgrade(db, session)
            raise AuthError(404, 'not found')

    def status(self, headers):
        with self.transaction() as db:
            db.execute('DELETE FROM sessions WHERE expires<=?', (self.clock(),))
            session = self._session(db, headers)
            cookie = None
            if session:
                csrf = session['csrf']
            else:
                csrf, cookie = self._new_session(db)
            enrolled = bool(db.execute('SELECT 1 FROM owner').fetchone())
            return dict(enrolled=enrolled, authenticated=bool(session and session['authenticated']), csrf=csrf), cookie


def totp(secret, timestamp, digits=6):
    key = base64.b32decode(secret + '=' * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack('>Q', int(timestamp) // 30), hashlib.sha1).digest()
    offset = digest[-1] & 15
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7fffffff
    return str(value % (10 ** digits)).zfill(digits)
