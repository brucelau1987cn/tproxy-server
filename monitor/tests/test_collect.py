import unittest
from pathlib import Path
import tempfile


class CollectorTests(unittest.TestCase):
    def test_host_numbers_from_actual_proc_not_virtual_memory(self):
        from monitor import HostReader
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc/'stat').write_text('cpu 100 0 100 800 0 0 0 0 0 0\n')
            (proc/'meminfo').write_text('MemTotal: 1000 kB\nMemAvailable: 600 kB\n')
            (proc/'uptime').write_text('5000.0 4000.0\n')
            (proc/'loadavg').write_text('0.10 0.05 0.00 1/100 1\n')
            reader = HostReader(proc=proc)
            first=reader.read()
            self.assertIsNone(first['cpu_percent'])
            self.assertEqual(first['mem_used'], 400*1024)
            self.assertEqual(first['mem_total'], 1000*1024)
            (proc/'stat').write_text('cpu 110 0 110 880 0 0 0 0 0 0\n')
            self.assertEqual(reader.read()['cpu_percent'],20)

    def test_service_read_is_allowlisted_and_does_not_expose_process_args(self):
        from monitor import service_status
        def run(args, **kwargs):
            self.assertEqual(args[:2], ['systemctl','show'])
            self.assertNotIn('ExecStart',args)
            return type('R',(),{'stdout':'Id=caddy.service\nActiveState=active\nMainPID=10\nNRestarts=0\nExecMainStartTimestampMonotonic=1000000\n','returncode':0})()
        services=service_status(run=run,uptime=5000)
        self.assertEqual(services,[{'id':'caddy','status':'active','pid':10,'restarts':0,'uptime_seconds':4999}])


if __name__=='__main__':unittest.main()
