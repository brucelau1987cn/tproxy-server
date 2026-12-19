import tempfile
import unittest
from pathlib import Path
from auth import AuthStore, AuthError

class SharedOriginsTests(unittest.TestCase):
    def test_two_https_origins_accepted_and_other_origin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=AuthStore(Path(tmp)/'auth.sqlite',setup_token='a'*64,origin='https://cdn.example.com',allowed_origins=('https://direct.example.com',),cookie_path='/')
            self.assertEqual(store.allowed_origins,frozenset({'https://cdn.example.com','https://direct.example.com'}))
            for origin in store.allowed_origins: store.authorize_origin({'Origin':origin})
            for origin in ('http://cdn.example.com','https://evil.example','null'):
                with self.assertRaises(AuthError): store.authorize_origin({'Origin':origin})
    def test_root_cookie_path_shares_authenticated_session_across_prefixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=AuthStore(Path(tmp)/'auth.sqlite',setup_token='a'*64,origin='https://cdn.example.com',allowed_origins=('https://direct.example.com',),cookie_path='/')
            _,cookie=store.status({})
            self.assertIn('Path=/',cookie)
            self.assertNotIn('Path=/legacy-admin/',cookie)
    def test_invalid_origin_and_cookie_config_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for index,kw in enumerate(({'allowed_origins':('http://direct.example.com',)}, {'cookie_path':'/admin'})):
                with self.subTest(kw=kw), self.assertRaises(ValueError):
                    AuthStore(Path(tmp)/('bad'+str(len(str(kw)))+'.sqlite'),setup_token='a'*64,origin='https://cdn.example.com',**kw)
    def test_allowlist_change_does_not_reset_totp_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'auth.sqlite'
            old=AuthStore(path,setup_token='a'*64,origin='https://cdn.example.com',allowed_origins=('https://direct.example.com',),cookie_path='/')
            with old.transaction() as db: db.execute('INSERT INTO owner VALUES(1,?,?)',('A'*32,123))
            new=AuthStore(path,setup_token=None,origin='https://cdn.example.com',allowed_origins=('https://direct.example.com',),cookie_path='/')
            with new.transaction() as db:self.assertEqual(tuple(db.execute('SELECT secret,last_step FROM owner').fetchone()),('A'*32,123))
if __name__=='__main__':unittest.main()
