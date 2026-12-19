import json, secrets, tempfile, unittest, threading, time
from pathlib import Path
import test_auth
from auth import AuthError

class KeyTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.pool={'k01':secrets.token_hex(16),'k02':secrets.token_hex(16)}
        self.active=self.root/'active'
        self.data={port:dict(instance=secrets.token_hex(16),items=[dict(id=i,enabled=i=='default',up=0,down=0,sessions=0) for i in ['default',*self.pool]]) for port in [8086,8088]}
        self.service=self.start()
    def start(self):
        from keys import KeyStore
        return KeyStore(self.root/'access.sqlite',self.active,self.pool,lambda port,*args:json.dumps(self.data[port]).encode())
    def test_create(self):
        value=self.service.change(dict(action='create',name='家人',revision=0))
        self.assertEqual(value['secret'],self.pool['k01'])
        self.assertEqual(self.active.read_text(),'k01\n')
        self.assertEqual(self.active.stat().st_mode&0o777,0o640)
        rows=self.start().snapshot();self.assertEqual(rows['revision'],1)
        self.assertEqual(rows['items'][1]['name'],'家人');self.assertFalse(rows['items'][1]['synced'])
        self.assertNotIn('secret',json.dumps(rows));self.assertNotIn(value['secret'],json.dumps(rows))
        for line in self.data.values():line['items'][1]['enabled']=True
        self.assertTrue(self.service.snapshot()['items'][1]['synced'])
        self.assertEqual(self.service.change(dict(action='reveal',id='k01',revision=1)),value)
        self.service.change(dict(action='disable',id='k01',revision=1));self.assertEqual(self.active.read_bytes(),b'')
        for line in self.data.values():line['items'][1]['enabled']=False
        self.service.snapshot();self.service.change(dict(action='enable',id='k01',revision=2));self.assertEqual(self.active.read_text(),'k01\n')

    def test_persistence_and_partial(self):
        self.data[8086]['items'][0].update(up=100,down=200,sessions=1)
        self.assertEqual(self.service.snapshot()['items'][0]['up'],100)
        self.data[8086]['items'][0]['up']=106
        self.assertEqual(self.start().snapshot()['items'][0]['up'],106)
        self.data[8086]['instance']=secrets.token_hex(16)
        self.data[8086]['items'][0].update(up=7,down=9,sessions=2)
        self.assertEqual(self.service.snapshot()['items'][0]['up'],113)
        self.data[8088]['items'][0]['up']=-1
        d=self.service.snapshot()['items'][0]; self.assertFalse(d['synced']);self.assertIsNone(d['sessions']);self.assertIsNone(d['up']);self.assertEqual(d['direct'],2)

    def test_concurrent_create_and_protection(self):
        from concurrent.futures import ThreadPoolExecutor
        def create(name):
            try:return self.service.change(dict(action='create',name=name,revision=0))['id']
            except AuthError as e:return e.status
        with ThreadPoolExecutor(2) as executor:self.assertCountEqual(executor.map(create,['A','B']),['k01',409])
        for cmd in [dict(action='disable',id='default'),dict(action='reveal',id='k02'),dict(action='create',name=' A'),dict(action='create',name='../../a'),dict(action='enable',id='k01')]:
            with self.assertRaises(AuthError):self.service.change(dict(cmd,revision=1))
        self.assertEqual(self.active.read_text(),'k01\n')

    def test_lost_database_must_not_reissue_keys(self):
        self.service.change(dict(action='create',name='A',revision=0))
        (self.root/'access.sqlite').rename(self.root/'backup.db')
        with self.assertRaises(Exception):self.start()
        self.assertFalse(self.active.read_bytes())

    def test_pool_identity(self):
        self.service.change(dict(action='create',name='A',revision=0))
        self.pool['k01']=secrets.token_hex(16)
        with self.assertRaises(Exception):self.start()

    def test_private_api(self):
        case=test_auth.AuthHttpTests();case.setUp();self.addCleanup(case.tearDown)
        case.server.keys=self.service
        self.assertEqual(case.request('/api/keys')[0],401)
        case.status();cmd={'action':'create','name':'Owner','revision':0}
        self.assertIn(case.request('/api/keys','POST',cmd)[0],(401,403))
        case.enroll();case.status()
        for h in [{'Origin':'https://other.invalid'},{'X-CSRF-Token':''}]:self.assertEqual(case.request('/api/keys','POST',cmd,h)[0],403)
        self.assertEqual(case.request('/api/keys','POST',cmd)[0],200)
        status,_,value=case.request('/api/keys');self.assertEqual(status,200);self.assertEqual(value['items'][1]['name'],'Owner');self.assertNotIn(self.pool['k01'],json.dumps(value))
        self.assertEqual(case.request('/api/keys?x=1')[0],400)
        case.request('/api/auth/logout','POST');self.assertEqual(case.request('/api/keys')[0],401)
