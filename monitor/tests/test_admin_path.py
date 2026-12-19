import unittest
from monitor import _admin_path

class AdminPathTests(unittest.TestCase):
    def test_maps_allowed_admin_paths_and_keeps_api_paths_root_relative(self):
        cases={
            '/admin':'/', '/admin/':'/', '/admin/index.html':'/index.html',
            '/admin/auth.html':'/auth.html','/admin/app.js':'/app.js',
            '/admin/api/stats?window=1h':'/api/stats?window=1h',
            '/admin/api/auth/status':'/api/auth/status',
            '/admin/api/connections':'/api/connections',
            '/legacy-admin/':'/', '/legacy-admin/api/stats?window=1h':'/api/stats?window=1h',
        }
        for path,want in cases.items():
            with self.subTest(path=path): self.assertEqual(_admin_path(path),want)
    def test_rejects_unexpected_and_encoded_paths(self):
        for path in ['/admin/private.py','/admin/.env','/admin/%2e%2e/api/stats','/admin//api/stats','/admin/keys.py']:
            with self.subTest(path=path): self.assertIsNone(_admin_path(path))
if __name__=='__main__': unittest.main()
