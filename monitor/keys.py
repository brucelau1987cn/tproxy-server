"""Small fixed inventory. No owner credentials, raw addresses or names in usage records."""
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from auth import AuthError


class KeyStore:
    def __init__(self, path, active, pool, get):
        self.lock = threading.RLock()
        self.path, self.active, self.pool, self.get = path, active, pool, get
        if not pool or len(set(pool.values())) != len(pool) or any(
            not re.fullmatch('k(0[1-9]|1[0-5])', k) or not re.fullmatch('[0-9a-f]{32}', v)
            for k,v in pool.items()):
            raise ValueError('invalid inventory')
        import hashlib
        self.pool=dict(pool)
        self.fingerprint=hashlib.sha256(json.dumps(self.pool,sort_keys=True).encode()).hexdigest()
        marker=active.parent/'.initialized'
        try:
            if not path.exists() and not marker.exists():
                with closing(sqlite3.connect(path)) as db,db:
                    db.executescript('''CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, enabled INTEGER, created INTEGER);
                        CREATE TABLE IF NOT EXISTS usage(port INTEGER,id TEXT,instance TEXT,up INTEGER,down INTEGER,total_up INTEGER,total_down INTEGER, PRIMARY KEY(port,id));
                        CREATE TABLE IF NOT EXISTS version(rev INTEGER NOT NULL);
                        INSERT INTO version SELECT 0 WHERE NOT EXISTS(SELECT 1 FROM version);''')
                    db.execute('CREATE TABLE inventory(fingerprint TEXT NOT NULL)')
                    db.execute('INSERT INTO inventory VALUES(?)',(self.fingerprint,))
            with self.db() as db:
                if not self.ids(db) <= self.pool.keys():
                    raise ValueError('inventory mismatch')
                marker.touch(mode=0o600,exist_ok=True)
                self.publish(db)
        except Exception:
            self.write_active(b'')
            raise

    def db(self):
        db=sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True,timeout=1)
        try:
            if db.execute('SELECT fingerprint FROM inventory').fetchall()!=[(self.fingerprint,)]:
                raise ValueError('inventory mismatch')
        except Exception:
            db.close()
            raise
        return closing(db)

    @staticmethod
    def ids(db):
        return {r[0] for r in db.execute('SELECT id FROM members')}

    def publish(self, db):
        data = ''.join(k+'\n' for k, in db.execute('SELECT id FROM members WHERE enabled=1 ORDER BY id')).encode()
        self.write_active(data)

    def write_active(self,data):
        if self.active.is_file() and not self.active.is_symlink() and self.active.read_bytes()==data:
            return
        with tempfile.NamedTemporaryFile(dir=self.active.parent, delete=False) as f:
            try:
                f.write(data); f.flush(); os.fchmod(f.fileno(),0o640); os.fsync(f.fileno())
                os.replace(f.name,self.active)
            finally:
                Path(f.name).unlink(missing_ok=True)
        d = os.open(self.active.parent,os.O_DIRECTORY)
        try:
            os.fsync(d)
        finally:
            os.close(d)

    @staticmethod
    def revision(db):
        return db.execute('SELECT rev FROM version').fetchone()[0]

    def change(self, data):
        action = data.get('action')
        field = 'name' if action=='create' else 'id'
        if action not in ('create','disable','enable','reveal') or set(data)!={'action','revision',field} or type(data['revision']) is not int or not isinstance(data[field],str):
            raise AuthError(400,'invalid request')
        with self.lock,self.db() as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if self.revision(db)!=data['revision']:
                    raise AuthError(409,'refresh required')
                if action=='create':
                    name = data['name']
                    if not re.fullmatch(r'[\u3400-\u9fffA-Za-z0-9 _-]{1,24}',name) or name!=name.strip():
                        raise AuthError(400,'invalid name')
                    free = sorted(self.pool.keys()-self.ids(db))
                    if not free or name=='原有接入' or db.execute('SELECT 1 FROM members WHERE name=?',(name,)).fetchone():
                        raise AuthError(409,'duplicate or full')
                    key = free[0]
                    db.execute('INSERT INTO members VALUES(?,?,1,?)',(key,name,int(time.time())))
                else:
                    key=data['id']
                    if key not in self.ids(db) or key not in self.pool:
                        raise AuthError(400,'unknown member')
                    if action!='reveal':
                        enabled = int(action=='enable')
                        if not db.execute('UPDATE members SET enabled=? WHERE id=? AND enabled<>?',(enabled,key,enabled)).rowcount:
                            raise AuthError(409,'refresh required')
                if action!='reveal':
                    db.execute('UPDATE version SET rev=rev+1')
            self.publish(db)
            result = dict(id=key,revision=self.revision(db))
            if action in ('create','reveal'):
                result['secret']=self.pool[key]
            return result

    def sample(self,port):
        try:
            data=json.loads(self.get(port,'/access-usage',16384))
            if not re.fullmatch(r'[a-f0-9]{16,64}',data['instance']):
                return None
            rows={}
            for row in data['items']:
                ident=row['id']
                if ident in rows or not re.fullmatch(r'default|k0[1-9]|k1[0-5]',ident):
                    return None
                if type(row['enabled']) is not bool or any(type(row[k]) is not int or not 0<=row[k]<2**60 for k in ('sessions','up','down')):
                    return None
                rows[ident]=row
            if not {'default',*self.pool} <= rows.keys():
                return None
            return data['instance'],rows
        except Exception:
            return None

    def snapshot(self):
        # Serialize observations so a slow earlier poll cannot overwrite a newer baseline.
        with self.lock,self.db() as db,db:
            self.publish(db)
            members=[('default','原有接入',1,0),*db.execute('SELECT * FROM members ORDER BY id')]
            sources={port:self.sample(port) for port in (int(os.environ.get('TGMON_DIRECT_ADMIN_PORT','8086')), int(os.environ.get('TGMON_CDN_ADMIN_PORT','8088')))}
            items=[]
            for key,name,enabled,created in members:
                totals=[0,0];counts=[];synced=True
                for port,line in sources.items():
                    if line is None:
                        counts.append(None);synced=False;continue
                    instance,rows=line
                    row=rows[key]
                    synced &= row['enabled']==bool(enabled)
                    counts.append(row['sessions'])
                    prev=db.execute('SELECT instance,up,down,total_up,total_down FROM usage WHERE port=? AND id=?',(port,key)).fetchone()
                    raw=(row['up'],row['down'])
                    combined=list(raw)
                    if prev:
                        for i,n in enumerate(raw):
                            delta=n if instance!=prev[0] else max(0,n-prev[i+1])
                            combined[i]=prev[i+3]+delta
                        if instance==prev[0] and any(n<prev[i+1] for i,n in enumerate(raw)):
                            counts[-1]=None;synced=False;continue
                    if not prev or (instance,*raw)!=prev[:3]:
                        db.execute('INSERT OR REPLACE INTO usage VALUES(?,?,?,?,?,?,?)',(port,key,instance,*raw,*combined))
                    for i,n in enumerate(combined):totals[i]+=n
                known=None not in counts
                items.append(dict(id=key,name=name,enabled=bool(enabled),created=created,synced=synced,
                    direct=counts[0],cdn=counts[1],sessions=sum(counts) if known else None,
                    up=totals[0] if known else None,down=totals[1] if known else None))
            return dict(revision=self.revision(db),capacity=len(self.pool),items=items)