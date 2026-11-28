import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PARSER = ROOT / 'tailscale/scripts/process-args.awk'


@unittest.skipUnless(os.name == 'posix', 'POSIX required')
class ProcessArgumentTests(unittest.TestCase):
    command = ['awk']

    def parse(self, payload, identity='/bin/daemon', required='--socket=/run/daemon.sock'):
        return subprocess.run(
            [*self.command, '-f', str(PARSER)], input=payload, capture_output=True,
            env=dict(os.environ, KST_PROCESS_IDENTITY=identity, KST_PROCESS_ARGUMENT=required),
            timeout=3,
        )

    def test_matches_complete_arguments_only(self):
        for payload, expected in [
            (b'/bin/daemon\0--socket=/run/daemon.sock\0', b'1 1\n'),
            (b'/bin/daemon-extra\0--socket=/run/daemon.sock\0', b'0 1\n'),
            (b'/bin/daemon\0--socket=/run/daemon.sock-extra\0', b'1 0\n'),
            (b'/bin/daemon\n--socket=/run/daemon.sock\0', b'0 0\n'),
        ]:
            with self.subTest(payload=payload):
                result = self.parse(payload)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(expected, result.stdout)

    def test_preserves_literal_escapes_newlines_and_spaces(self):
        identity = '/path with spaces/daemon\\name'
        required = '--socket=/path\nwith\\escapes'
        result = self.parse((identity + '\0' + required + '\0').encode(), identity, required)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(b'1 1\n', result.stdout)

    def test_optional_argument_and_empty_cmdline(self):
        self.assertEqual(b'1 1\n', self.parse(b'/bin/daemon\0', required='').stdout)
        self.assertEqual(b'0 0\n', self.parse(b'').stdout)

    def test_read_error_does_not_report_success(self):
        result = subprocess.run([*self.command, '-f', str(PARSER), '/proc/does-not-exist/cmdline'],
                                capture_output=True, timeout=3)
        self.assertNotEqual(0, result.returncode)

    def test_read_from_exited_process_fails_promptly(self):
        process = subprocess.Popen(['sleep', '30'])
        try:
            with open(f'/proc/{process.pid}/cmdline', 'rb', buffering=0) as stream:
                process.terminate()
                process.wait(timeout=3)
                result = subprocess.run([*self.command, '-f', str(PARSER)], stdin=stream,
                                        capture_output=True, timeout=3)
                self.assertNotEqual(0, result.returncode)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


@unittest.skipUnless(shutil.which('busybox'), 'BusyBox awk required')
class BusyboxProcessArgumentTests(ProcessArgumentTests):
    command = [shutil.which('busybox') or 'busybox', 'awk']
