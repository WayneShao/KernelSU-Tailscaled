import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / 'tailscale/scripts/process-context.sh'


@unittest.skipUnless(os.name == 'posix', 'POSIX shell required')
class ProcessContextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='kst-cgroups-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.proc = self.root / 'proc'
        (self.proc / '42').mkdir(parents=True)
        self.membership = self.proc / '42/cgroup'
        self.membership.write_text('0::/uid_10234/pid_42\n')
        self.mountinfo = self.proc / '42/mountinfo'
        self.mountinfo.write_text('')

    def mount(self, name='unified', kind='cgroup2', options='rw', root='/'):
        mount = self.root / name
        mount.mkdir()
        with self.mountinfo.open('a') as stream:
            stream.write(f'31 20 0:28 {root} {mount} rw - {kind} cgroup {options}\n')
        return mount

    def run_escape(self, setup=''):
        return subprocess.run(
            ['sh', '-c', '''
              . "$1"
              awk_command() { command awk "$@"; }
              log() { printf '%s: %s\n' "$1" "$2"; }
              ''' + setup + '\nescape_app_cgroups 42 "$2"; printf "startup-continued\\n"',
             'context-test', str(LIBRARY), str(self.proc)],
            capture_output=True, text=True, timeout=5,
        )

    def assert_continued(self, result):
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('startup-continued', result.stdout)

    def test_unified_move_is_verified_against_new_membership(self):
        destination = self.mount() / 'cgroup.procs'
        destination.touch()
        # Emulate the kernel updating /proc after a successful cgroup.procs write.
        result = self.run_escape('''
          context_proc=$2
          cat() {
            if [ "$1" = "$context_proc/42/cgroup" ] &&
              [ -s "${context_proc%/proc}/unified/cgroup.procs" ]; then
              printf '0::/\n'
            else command cat "$@"; fi
          }
        ''')
        self.assert_continued(result)
        self.assertEqual('42\n', destination.read_text())
        self.assertIn('move accepted', result.stdout)
        self.assertNotIn('remains in App', result.stdout)

    def test_accepted_write_with_unchanged_membership_warns(self):
        destination = self.mount() / 'cgroup.procs'
        destination.touch()
        result = self.run_escape()
        self.assert_continued(result)
        self.assertEqual('42\n', destination.read_text())
        self.assertIn('remains in App cgroup', result.stdout)

    def test_missing_destination_is_not_created(self):
        destination = self.mount() / 'cgroup.procs'
        result = self.run_escape()
        self.assert_continued(result)
        self.assertFalse(destination.exists())
        self.assertIn('No usable system cgroup', result.stdout)

    @unittest.skipIf(os.name != 'posix' or os.geteuid() == 0, 'Permission test must run unprivileged')
    def test_permission_denied_does_not_abort_startup(self):
        destination = self.mount() / 'cgroup.procs'
        destination.write_text('unchanged\n')
        destination.chmod(0o400)
        result = self.run_escape()
        self.assert_continued(result)
        self.assertEqual('unchanged\n', destination.read_text())
        self.assertIn('Cgroup move failed', result.stdout)
        self.assertIn('remains in App cgroup', result.stdout)

    def test_v1_tasks_fallback_and_hybrid_hierarchies(self):
        self.membership.write_text('2:cpu,cpuacct:/uid_10234/pid_42\n0::/apps/example\n3:cpuset:/foreground\n')
        cpu = self.mount('cpuctl', 'cgroup', 'rw,cpu,cpuacct')
        unified = self.mount()
        cpuset = self.mount('cpuset', 'cgroup', 'rw,cpuset')
        (cpu / 'tasks').touch()
        (unified / 'cgroup.procs').touch()
        (cpuset / 'cgroup.procs').write_text('unchanged\n')
        result = self.run_escape()
        self.assert_continued(result)
        self.assertEqual('42\n', (cpu / 'tasks').read_text())
        self.assertEqual('42\n', (unified / 'cgroup.procs').read_text())
        self.assertEqual('unchanged\n', (cpuset / 'cgroup.procs').read_text())

    def test_android_shared_memory_parent_fallback(self):
        self.membership.write_text('4:memory:/apps/uid_10234/pid_42\n')
        mount = self.mount('memcg', 'cgroup', 'rw,memory')
        (mount / 'apps').mkdir()
        destination = mount / 'apps/cgroup.procs'
        destination.touch()
        result = self.run_escape()
        self.assert_continued(result)
        self.assertEqual('42\n', destination.read_text())

    def test_subtree_bind_mount_is_not_a_system_destination(self):
        destination = self.mount(root='/uid_10234') / 'cgroup.procs'
        destination.write_text('unchanged\n')
        result = self.run_escape()
        self.assert_continued(result)
        self.assertEqual('unchanged\n', destination.read_text())
        self.assertIn('No usable system cgroup', result.stdout)

    def test_root_shared_apps_and_system_groups_are_left_alone(self):
        destination = self.mount() / 'cgroup.procs'
        destination.write_text('unchanged\n')
        for group in ['/', '/apps', '/uid_0/pid_42', '/foreground', '/system.slice/service']:
            with self.subTest(group=group):
                self.membership.write_text(f'0::{group}\n')
                result = self.run_escape()
                self.assert_continued(result)
                self.assertNotIn('WARN', result.stdout)
                self.assertEqual('unchanged\n', destination.read_text())

    def test_missing_proc_or_mountinfo_is_nonfatal(self):
        for path in [self.mountinfo, self.membership]:
            path.unlink()
            result = self.run_escape()
            self.assert_continued(result)
            self.assertIn('Cannot inspect', result.stdout)


if __name__ == '__main__':
    unittest.main()
