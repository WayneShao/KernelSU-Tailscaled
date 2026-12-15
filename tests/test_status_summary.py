import hashlib
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CANONICAL = (ROOT / 'module.prop').read_text()
VERSION_CODE = next(line for line in CANONICAL.splitlines() if line.startswith('versionCode='))
HOOKS = ('control.sh', 'action.sh', 'service.sh', 'uninstall.sh')


@unittest.skipUnless(os.name == 'posix', 'Run under Linux/WSL')
class StatusSummaryMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='kst-summary-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mod = self.root / 'modules/kernelsu-tailscaled'
        self.mod.mkdir(parents=True)
        self.prop = self.mod / 'module.prop'
        self.prop.write_text(CANONICAL)
        self.staged = self.root / 'modules_update/kernelsu-tailscaled'
        self.state = self.root / 'state'
        self.current = self.state / 'current'
        self.bundle = self.release(CANONICAL)
        self.current.symlink_to(self.bundle)
        for hook in HOOKS:
            shutil.copyfile(self.bundle / hook, self.mod / hook)
        self.commands = self.root / 'commands'
        self.commands.mkdir()
        self.command('date', 'echo 12:34')

    def command(self, name, body):
        path = self.commands / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def release(self, prop):
        code = next(line.split('=', 1)[1] for line in prop.splitlines() if line.startswith('versionCode='))
        manifest = f'{hashlib.sha256(prop.encode()).hexdigest()}  module.prop\n'
        path = self.state / 'releases' / f'{code}-{hashlib.sha256(manifest.encode()).hexdigest()}'
        (path / 'scripts').mkdir(parents=True)
        for name in ('bundle-lib.sh', 'status-summary.sh'):
            shutil.copyfile(ROOT / 'scripts' / name, path / 'scripts' / name)
        for hook in HOOKS:
            shutil.copyfile(ROOT / hook, path / hook)
        (path / 'bundle.sha256').write_text(manifest)
        (path / 'module.prop').write_text(prop)
        (path / 'engine-version').write_text('v1.106.5\n')
        return path

    def refresh(self, bundle=None, shell=('sh',), busybox=''):
        bundle = bundle or self.bundle
        result = subprocess.run([*shell, str(bundle / 'scripts/status-summary.sh')],
                                env=dict(os.environ, MODDIR=str(self.mod), TS_DIR=str(self.state),
                                         BUNDLE_DIR=str(bundle), KST_STAGED_DIR=str(self.staged),
                                         KST_BUSYBOX=busybox, KST_CLI_TIMEOUT='1',
                                         PATH=str(self.commands) + ':' + os.environ['PATH']),
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(list(self.mod.glob('*module.prop.*')))

    def assert_summary(self):
        lines = self.prop.read_text().splitlines()
        self.assertEqual([line for line in CANONICAL.splitlines() if not line.startswith('description=')],
                         [line for line in lines if not line.startswith('description=')])
        descriptions = [line for line in lines if line.startswith('description=')]
        self.assertEqual(1, len(descriptions))
        self.assertIn('description=[12:34 | ', descriptions[0])
        self.assertIn('Tailscale(v1.106.5)', descriptions[0])
        self.assertEqual(0o644, self.prop.stat().st_mode & 0o777)
        self.assertEqual(CANONICAL, (self.bundle / 'module.prop').read_text())

    def test_repairs_missing_empty_truncated_or_malformed_identity(self):
        for text in (None, '', 'description=old\n', 'name=\nversion=Unknown\nauthor=Unknown\n',
                     CANONICAL.replace('KernelSU-Tailscaled\n', '   \n'), CANONICAL + 'author=Unknown\n',
                     CANONICAL.replace(VERSION_CODE, 'versionCode=0'), CANONICAL + 'description=old\n'):
            with self.subTest(text=text):
                if text is None:
                    self.prop.unlink()
                else:
                    self.prop.write_text(text)
                self.refresh()
                self.assert_summary()

    def test_same_summary_skips_replacement(self):
        self.refresh()
        self.assert_summary()
        stat = self.prop.stat()
        self.command('date', 'echo 13:00')
        shells = [('sh',)]
        if shutil.which('mksh'):
            shells.append(('mksh',))
        if shutil.which('busybox'):
            shells.append(('busybox', 'sh'))
        for shell in shells:
            with self.subTest(shell=shell):
                self.refresh(shell=shell)
                self.assertEqual(stat.st_ino, self.prop.stat().st_ino)
                self.assertEqual(stat.st_mtime_ns, self.prop.stat().st_mtime_ns)
                self.assert_summary()
        (self.state / 'run').mkdir()
        (self.state / 'run/lifecycle').write_text('running\n')
        self.refresh()
        self.assertIn('[13:00 | service is running]', self.prop.read_text())

    def test_same_description_cannot_mask_metadata_damage(self):
        self.refresh()
        self.prop.write_text(''.join(line for line in self.prop.read_text().splitlines(True)
                                    if not line.startswith('author=')))
        self.refresh()
        self.assert_summary()

    def test_ip_requires_success_and_is_bounded(self):
        (self.state / 'run').mkdir()
        (self.bundle / 'bin').mkdir()
        cli = self.bundle / 'bin/tailscale'
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.state / 'run/tailscaled.sock'))
            for body, expected in [('echo 100.1.2.3; exit 1', 'not ready'),
                                   ('echo 100.1.2.4; echo 100.1.2.5', '100.1.2.4'),
                                   ('exec sleep 30', 'not ready')]:
                cli.write_text('#!/bin/sh\n' + body + '\n')
                cli.chmod(0o755)
                for tool in ['', shutil.which('busybox')]:
                    if tool is not None:
                        with self.subTest(body=body, busybox=tool):
                            self.refresh(busybox=tool)
                            self.assertIn(f' | {expected} | UI ready', self.prop.read_text())

    def test_recovery_does_not_depend_on_engine_selection(self):
        scripts = self.bundle / 'tailscale/scripts'
        scripts.mkdir(parents=True)
        shutil.copyfile(ROOT / 'tailscale/scripts/engine-lib.sh', scripts / 'engine-lib.sh')
        (self.state / 'engine-current').symlink_to('broken')
        self.prop.write_text('description=lost\n')
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())

    def test_refresh_does_not_overwrite_concurrent_installer(self):
        self.command('chmod', 'echo installed > "$MODDIR/module.prop"\nexec /bin/chmod "$@"')
        self.refresh()
        self.assertEqual('installed\n', self.prop.read_text())

    def test_refuses_invalid_source_even_with_matching_hash(self):
        for prop in (CANONICAL + 'name=other\n', CANONICAL.replace('WayneShao; based on ryukora and ANASFANANI', 'Unknown'),
                     CANONICAL.replace('name=KernelSU-Tailscaled', 'name=   '), CANONICAL.replace('id=kernelsu-tailscaled', 'id=other'),
                     CANONICAL.replace(VERSION_CODE, 'versionCode=0')):
            with self.subTest(prop=prop):
                bad = self.release(prop)
                self.current.unlink()
                self.current.symlink_to(bad)
                self.refresh(bad)
                self.assertEqual(CANONICAL, self.prop.read_text())

    def test_rejects_tampered_source_and_symlinks(self):
        canonical = self.bundle / 'module.prop'
        canonical.write_text(CANONICAL + 'extra=tampered\n')
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        canonical.unlink()
        canonical.symlink_to(self.prop)
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        canonical.unlink()
        canonical.write_text(CANONICAL)
        self.prop.unlink()
        self.prop.symlink_to(canonical)
        self.refresh()
        self.assertTrue(self.prop.is_symlink())
        self.assertEqual(CANONICAL, canonical.read_text())

    def test_different_active_version_and_stale_supervisor_are_skipped(self):
        other = CANONICAL.replace(VERSION_CODE, 'versionCode=29999999')
        self.prop.write_text(other)
        self.refresh()
        self.assertEqual(other, self.prop.read_text())
        self.current.unlink()
        self.current.symlink_to(self.release(other))
        self.prop.write_text('description=lost\n')
        self.refresh()
        self.assertEqual('description=lost\n', self.prop.read_text())

    def test_manifest_covered_prop_is_restored_exactly(self):
        shutil.copyfile(self.bundle / 'bundle.sha256', self.mod / 'bundle.sha256')
        self.prop.write_text('description=lost\n')
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        (self.mod / 'bundle.sha256').write_text('other release\n')
        self.prop.write_text('')
        self.refresh()
        self.assertEqual('', self.prop.read_text())

    def test_pending_update_requires_matching_stage_and_active_hooks(self):
        (self.mod / 'update').touch()
        self.prop.write_text('')
        self.refresh()
        self.assertEqual('', self.prop.read_text())
        shutil.copytree(self.bundle, self.staged)
        for path in (self.staged / 'bundle.sha256', self.staged / 'module.prop', self.mod / 'control.sh'):
            with self.subTest(path=path):
                contents = path.read_bytes()
                path.write_text('other version')
                self.refresh()
                self.assertEqual('', self.prop.read_text())
                path.write_bytes(contents)
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        self.assertTrue((self.mod / 'update').exists())

    def test_failed_chmod_or_change_during_refresh_cancels_publication(self):
        self.command('chmod', 'exit 1')
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        self.command('chmod', 'touch "$MODDIR/update"\nexec /bin/chmod "$@"')
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
        (self.mod / 'update').unlink()
        self.command('chmod', 'rm "$TS_DIR/current"\nexec /bin/chmod "$@"')
        self.refresh()
        self.assertEqual(CANONICAL, self.prop.read_text())
