import unittest
import tempfile
import time
import threading
from pathlib import Path
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from monitor import MetricState, parse_metrics


def sources(up=100, down=200):
    m = parse_metrics(f'tproxy_sessions_live 1\ntproxy_streams_live 2\ntproxy_bytes_up_total {up}\ntproxy_bytes_down_total {down}\ntproxy_pending_bytes 0\ntproxy_streams_rejected_total 0\ntproxy_backend_dial_failures_total 0\ntproxy_limit_hits_total 0')
    return {i:{'metrics':m,'ready':True,'pid':9} for i in ('direct','cdn')}


class ResilienceTests(unittest.TestCase):
    def test_stale_snapshot_never_reports_healthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=MetricState(tmp+'/h.sqlite')
            s.ingest(time.time()-50,sources(),{},[])
            d=s.snapshot('1h')
            self.assertTrue(d['stale'])
            self.assertEqual(d['summary']['health'],'degraded')
            self.assertIn('last_success_at',d)
            s.close()

    def test_no_observed_interval_means_today_unknown_and_midnight_not_fabricated(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=MetricState(tmp+'/h.sqlite')
            # 2027-01-15 midnight in Shanghai, using a timestamp calculated by datetime.
            from datetime import datetime,timezone,timedelta
            midnight=datetime(2027,1,15,tzinfo=timezone(timedelta(hours=8))).timestamp()
            s.ingest(midnight-2,sources(),{},[])
            self.assertIsNone(s.snapshot('1h')['summary']['today_up'])
            s.ingest(midnight+3,sources(120,240),{},[])
            d=s.snapshot('1h')['summary']
            self.assertIsNone(d['today_up'])
            self.assertTrue(d['today_incomplete'])
            s.ingest(midnight+8,sources(150,300),{},[])
            d=s.snapshot('1h')['summary']
            self.assertEqual(d['today_up'],60)
            self.assertTrue(d['today_incomplete'])
            self.assertIsNotNone(d['coverage_started_at'])
            s.close()

    def test_ready_error_keeps_successful_metrics(self):
        from monitor import fetch_relay
        def get(port,path,limit):
            if path=='/readyz':raise TimeoutError()
            return b'tproxy_sessions_live 2\n'
        d=fetch_relay('direct',get=get)
        self.assertEqual(d['metrics']['tproxy_sessions_live'],2)
        self.assertFalse(d['ready'])

    def test_service_command_timeout_returns_unknown_not_raises(self):
        from monitor import service_status
        import subprocess
        def run(*a,**k):raise subprocess.TimeoutExpired('systemctl',2)
        self.assertTrue(all(x['status']=='unknown' for x in service_status(run=run,uptime=100)))

    def test_host_failure_does_not_discard_healthy_lines(self):
        from monitor import collect_once
        class Reader:
            def read(self):raise OSError('proc unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            s=MetricState(tmp+'/h.sqlite')
            with patch('monitor.fetch_relay',return_value=sources()['direct']),patch('monitor.service_status',return_value=[]):
                collect_once(s,Reader())
            d=s.snapshot('1h')
            self.assertTrue(all(x['ok'] for x in d['lines']))
            self.assertIsNone(d['host']['cpu_percent'])
            self.assertFalse(d['host']['ok'])
            s.close()

    def test_slow_drip_has_absolute_deadline(self):
        from monitor import local_get
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_GET(self):
                self.send_response(200);self.send_header('Content-Length','20');self.end_headers()
                try:
                    for _ in range(20):self.wfile.write(b'x');self.wfile.flush();time.sleep(.08)
                except (BrokenPipeError,ConnectionResetError):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        start=time.monotonic()
        try:
            self.assertRaises(Exception,local_get,server.server_port,'/metrics',100,deadline_seconds=.25)
            self.assertLess(time.monotonic()-start,.7)
        finally:server.shutdown();server.server_close();t.join()


if __name__=='__main__':unittest.main()
