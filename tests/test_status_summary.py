import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'posix', 'POSIX shell required')
class StatusSummaryTests(unittest.TestCase):
    shell = ['sh']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='kst-summary-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mod = self.root / 'module'
        self.state = self.root / 'state'
        self.bundle = self.root / 'bundle'
        self.commands = self.root / 'commands'
        for path in [self.mod, self.state / 'run', self.bundle / 'bin', self.commands]:
            path.mkdir(parents=True)
        self.prop = self.mod / 'module.prop'
        self.prop.write_text('id=kernelsu-tailscaled\nversion=test\ndescription=old\ncustom=keep\n')
        (self.bundle / 'engine-version').write_text('1.104.2\n')
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\ncat "$TS_DIR/ip"\n')
        (self.bundle / 'bin/tailscale').chmod(0o755)
        (self.state / 'ip').write_text('100.100.1.1\n')
        (self.state / 'run/lifecycle').write_text('running\n')
        # Change the clock without waiting a minute to test duplicate suppression.
        (self.commands / 'date').write_text('#!/bin/sh\ncat "$TS_DIR/clock"\n')
        (self.commands / 'date').chmod(0o755)
        (self.state / 'clock').write_text('12:00\n')
        self.env = dict(os.environ, MODDIR=str(self.mod), TS_DIR=str(self.state),
                        BUNDLE_DIR=str(self.bundle), KST_STAGED_DIR=str(self.root / 'staged'),
                        KST_CLI_TIMEOUT='1', KST_BUSYBOX=str(self.root / 'absent-busybox'),
                        PATH=str(self.commands) + ':' + os.environ['PATH'])

    def summary(self):
        result = subprocess.run([*self.shell, str(ROOT / 'scripts/status-summary.sh')],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(0, result.returncode, result.stderr)
        return self.prop.read_text()

    def test_unchanged_status_keeps_file_and_last_change_timestamp(self):
        first = self.summary()
        stat = self.prop.stat()
        (self.state / 'clock').write_text('12:30\n')
        self.assertEqual(first, self.summary())
        self.assertEqual(stat.st_ino, self.prop.stat().st_ino)
        self.assertEqual(stat.st_mtime_ns, self.prop.stat().st_mtime_ns)
        self.assertEqual([], list(self.mod.glob('*.tmp.*')))
        self.assertIn('[12:00 | service is running]', first)
        self.assertIn('custom=keep\n', first)

    def test_lifecycle_ip_and_update_changes_refresh_description(self):
        self.summary()
        (self.state / 'clock').write_text('12:30\n')
        (self.state / 'run/lifecycle').write_text('failed\n')
        self.assertIn('[12:30 | service failed]', self.summary())
        (self.state / 'ip').write_text('100.100.1.2\n')
        self.assertIn('100.100.1.2', self.summary())
        staged = Path(self.env['KST_STAGED_DIR'])
        staged.mkdir()
        (staged / 'module.prop').write_text('version=next\n')
        self.assertIn('update pending reboot: next', self.summary())
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.state / 'run/tailscaled.sock'))
            self.assertIn('UI ready', self.summary())

    def test_hung_cli_is_bounded_and_falls_back(self):
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\nexec sleep 30\n')
        start = time.monotonic()
        self.assertIn('not ready', self.summary())
        self.assertLess(time.monotonic() - start, 3)

    @unittest.skipUnless(shutil.which('busybox'), 'BusyBox timeout required')
    def test_busybox_timeout_bounds_summary(self):
        self.env['KST_BUSYBOX'] = shutil.which('busybox')
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\nexec sleep 30\n')
        start = time.monotonic()
        self.assertIn('not ready', self.summary())
        self.assertLess(time.monotonic() - start, 3)

    def test_failed_cli_does_not_publish_its_stdout_as_an_ip(self):
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\necho 100.1.2.3\nexit 1\n')
        self.assertIn('not ready', self.summary())


@unittest.skipUnless(shutil.which('mksh'), 'Android mksh compatibility required')
class MkshStatusSummaryTests(StatusSummaryTests):
    shell = [shutil.which('mksh') or 'mksh']


@unittest.skipUnless(shutil.which('busybox'), 'BusyBox ash compatibility required')
class BusyboxStatusSummaryTests(StatusSummaryTests):
    shell = [shutil.which('busybox') or 'busybox', 'sh']
