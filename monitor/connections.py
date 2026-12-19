"""Bounded read-only relay session telemetry; no on-disk session/IP storage."""
import copy
import hashlib
import ipaddress
import json
import math
import os
import re
import time

PORTS = {'direct': int(os.environ.get('TGMON_DIRECT_ADMIN_PORT','8086')), 'cdn': int(os.environ.get('TGMON_CDN_ADMIN_PORT','8088'))}
SESSION_FIELDS = ('id', 'profile', 'client_ip', 'carrier', 'created_at', 'last_activity_at',
                  'streams', 'bytes_up', 'bytes_down', 'pending_bytes')


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate field')
        value[key] = item
    return value


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 2**53 - 1


def _integer(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _validate(raw, now):
    generated = raw['generated_at']
    total, truncated, sessions = raw['total'], raw['truncated'], raw['sessions']
    if not _number(generated) or not now - 20 <= generated <= now + 2:
        raise ValueError('sample age')
    if not _integer(total) or type(truncated) is not bool or type(sessions) is not list or len(sessions) > 500:
        raise ValueError('invalid header')
    if total < len(sessions) or truncated != (total > len(sessions)):
        raise ValueError('invalid count')
    clean, seen = [], set()
    for session in sessions:
        item = {key: session[key] for key in SESSION_FIELDS}
        ident, profile, ip, carrier = (item[k] for k in ('id', 'profile', 'client_ip', 'carrier'))
        if type(ident) is not str or not re.fullmatch(r'[0-9a-f]{32,64}', ident) or ident in seen:
            raise ValueError('invalid id')
        seen.add(ident)
        # Match Go's UTF-8 byte bound without treating a label as HTML or an identifier.
        # Reject C0/C1 controls; punctuation and non-ASCII names remain plain JSON text.
        if (type(profile) is not str or not profile or len(profile.encode('utf-8')) > 64
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in profile)):
            raise ValueError('invalid profile')
        if type(ip) is not str or len(ip) > 45 or '%' in ip:
            raise ValueError('invalid address')
        item['client_ip'] = str(ipaddress.ip_address(ip))
        if carrier not in ('https', 'https-lanes', 'websocket', 'websocket-lanes'):
            raise ValueError('invalid carrier')
        created, activity = item['created_at'], item['last_activity_at']
        if not _number(created) or not _number(activity) or not 0 < created <= activity <= generated:
            raise ValueError('invalid timestamps')
        if not all(_integer(item[key]) for key in ('streams', 'bytes_up', 'bytes_down', 'pending_bytes')):
            raise ValueError('invalid counters')
        clean.append(item)
    return dict(generated_at=generated, total=total, truncated=truncated, sessions=clean)


def fetch_connections(ident, get=None, now=None):
    if get is None:
        from monitor import local_get
        get = local_get
    try:
        body = get(PORTS[ident], '/connections', 1048576)
        if type(body) is not bytes or len(body) > 1048576:
            raise ValueError('response size')
        raw = json.loads(body, object_pairs_hook=_unique_object)
        data = _validate(raw, time.time() if now is None else now)
        return {'available': True, 'data': data}
    except Exception:
        # Do not return exception text, response fragments or secret-bearing fields.
        return {'available': False, 'error': '连接详情暂不可用'}


class ConnectionState:
    def __init__(self):
        import threading
        self.lock = threading.RLock()
        self.previous = {}
        self.current = None

    def ingest(self, ts, inputs):
        with self.lock:
            items, lines, previous = [], [], {}
            for ident in PORTS:
                source = inputs.get(ident, {})
                kind = 'client' if ident == 'direct' else 'cdn_peer'
                available = bool(source.get('available'))
                data = source.get('data', {})
                lines.append(dict(id=ident, available=available, total=data['total'] if available else None,
                                  truncated=data['truncated'] if available else False, source_kind=kind,
                                  generated_at=data['generated_at'] if available else None,
                                  error=None if available else '连接详情暂不可用'))
                if not available:
                    continue
                generated, pid = data['generated_at'], source.get('pid')
                for session in data['sessions']:
                    key = (ident, pid, session['id'])
                    old = self.previous.get(key)
                    up, down = session['bytes_up'], session['bytes_down']
                    rates = (None, None)
                    if old and _integer(pid) and pid > 0:
                        dt = generated - old[0]
                        if 0 < dt <= 20 and up >= old[1] and down >= old[2]:
                            rates = ((up - old[1]) / dt, (down - old[2]) / dt)
                    # Baselines deliberately contain no source addresses or profile labels.
                    previous[key] = (generated, up, down)
                    opaque = hashlib.sha256(f'{ident}:{pid}:{session["id"]}'.encode()).hexdigest()
                    items.append(dict(id=opaque, line=ident, source_ip=session['client_ip'], source_kind=kind,
                                      profile=session['profile'], carrier=session['carrier'],
                                      created_at=session['created_at'], last_activity_at=session['last_activity_at'],
                                      duration_seconds=int(generated - session['created_at']),
                                      idle_seconds=int(generated - session['last_activity_at']),
                                      streams=session['streams'], bytes_up=up, bytes_down=down,
                                      up_bps=rates[0], down_bps=rates[1], pending_bytes=session['pending_bytes']))
            self.previous = previous
            any_available = any(line['available'] for line in lines)
            summary = dict(sessions=sum(line['total'] for line in lines) if all(line['available'] for line in lines) else None,
                           sources=len({item['source_ip'] for item in items}) if any_available else None,
                           direct_sessions=lines[0]['total'], cdn_sessions=lines[1]['total'])
            generated = min((line['generated_at'] for line in lines if line['available']), default=ts)
            self.current = dict(generated_at=generated, stale=False, available=any_available, summary=summary, lines=lines, items=items)

    def snapshot(self, now=None):
        with self.lock:
            if self.current is None:
                self.ingest(0, {})
            value = copy.deepcopy(self.current)
            sampled_now = time.time() if now is None else now
            value['stale'] = sampled_now - value['generated_at'] > 20
            for line in value['lines']:
                line['stale'] = not line['available'] or sampled_now - line['generated_at'] > 20
            return value
