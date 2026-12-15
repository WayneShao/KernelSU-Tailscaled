import json
import os
import shutil
import subprocess
import unittest

from tests import test_runtime_behavior


ROOT = test_runtime_behavior.ROOT


@unittest.skipUnless(os.name == 'posix', 'POSIX shell required')
class ActionShutdownTests(unittest.TestCase):
    def exercise_action(self, shell, standalone=False):
        runtime = test_runtime_behavior.RuntimeBehaviorTests()
        runtime.setUp()
        try:
            for name in ['action.sh', 'control.sh']:
                shutil.copyfile(ROOT / name, runtime.mod / name)
            shutil.copytree(ROOT / 'scripts', runtime.bundle / 'scripts')
            (runtime.state / 'releases').mkdir()
            selected = runtime.state / 'releases/fixture'
            runtime.bundle.rename(selected)
            runtime.bundle = selected
            runtime.bin = selected / 'bin'
            runtime.scripts = selected / 'tailscale/scripts'
            runtime.service = runtime.scripts / 'tailscale-service'
            # Test the complete chain with the same shell for bare "sh" calls
            # and explicitly launched runtime children.
            wrapper = runtime.bin / 'sh'
            wrapper.write_text('#!/bin/sh\nexec ' + shell + ' "$@"\n')
            wrapper.chmod(0o755)
            runtime.env.update(BUNDLE_DIR=str(selected), KST_SHELL=str(wrapper),
                               PATH=str(runtime.bin) + ':' + os.environ['PATH'],
                               KST_LEGACY_DIR=str(runtime.root / 'absent-legacy'),
                               KST_BUSYBOX=runtime.busybox_adapter() if shutil.which('busybox') else str(runtime.root / 'absent-busybox'))
            if standalone:
                runtime.env['ASH_STANDALONE'] = '1'
            (runtime.state / 'current').symlink_to(selected)

            def run(script, *args):
                result = subprocess.run([str(wrapper), str(runtime.mod / script), *args],
                                        env=runtime.env, capture_output=True, text=True, timeout=15)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                return result

            run('control.sh', 'start')
            stopped = run('action.sh')
            self.assertIn('Tailscale runtime stopped', stopped.stdout)
            self.assertTrue((runtime.mod / 'disable').exists())
            status = json.loads(run('control.sh', 'status-json').stdout)
            self.assertEqual('disabled', status['lifecycle'])
            self.assertTrue(all(value == 'stopped' for value in status['components'].values()))
            # Matches manager re-enable followed by the existing WebUI restart.
            (runtime.mod / 'disable').unlink()
            run('control.sh', 'restart')
            status = json.loads(run('control.sh', 'status-json').stdout)
            self.assertEqual('running', status['components']['daemon'])
            run('control.sh', 'stop')
        finally:
            runtime.tearDown()

    def test_action_under_host_shell(self):
        self.exercise_action('/bin/sh')

    @unittest.skipUnless(shutil.which('mksh'), 'Android mksh required')
    def test_action_under_mksh(self):
        self.exercise_action(shutil.which('mksh'))

    @unittest.skipUnless(shutil.which('busybox'), 'BusyBox standalone ash required')
    def test_action_under_busybox_standalone(self):
        self.exercise_action(shutil.which('busybox') + ' sh', standalone=True)
