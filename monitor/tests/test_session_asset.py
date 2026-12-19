import unittest,threading,tempfile,http.client
from pathlib import Path
from monitor import MetricState,make_server
class AssetTests(unittest.TestCase):
 def test_keys_script_served_as_self_hosted_javascript(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/'keys.js').write_text('key-script-fixture');s=MetricState(str(root/'history.sqlite'));server=make_server(s,root,port=0);t=threading.Thread(target=server.serve_forever);t.start()
   try:
    c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3);c.request('GET','/keys.js');r=c.getresponse();self.assertEqual(r.status,200);self.assertTrue(r.getheader('Content-Type').startswith('text/javascript'));self.assertEqual(r.read(),b'key-script-fixture');c.close()
   finally:server.shutdown();server.server_close();t.join();s.close()
 def test_session_script_served_as_self_hosted_javascript(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/'session.js').write_text('session-script-fixture');s=MetricState(str(root/'history.sqlite'));server=make_server(s,root,port=0);t=threading.Thread(target=server.serve_forever);t.start()
   try:
    c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3);c.request('GET','/session.js');r=c.getresponse();self.assertEqual(r.status,200);self.assertTrue(r.getheader('Content-Type').startswith('text/javascript'));self.assertEqual(r.read(),b'session-script-fixture');c.close()
   finally:server.shutdown();server.server_close();t.join();s.close()
