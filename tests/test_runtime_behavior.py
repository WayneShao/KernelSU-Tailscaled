import concurrent.futures
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'posix' and Path('/proc').exists(), 'Linux behavior tests; run in WSL')
class RuntimeBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kst-runtime-')
        self.root = Path(self.temp.name)
        self.bundle = self.root / 'bundle'
        self.state = self.root / 'state'
        self.mod = self.root / 'module'
        self.bin = self.bundle / 'bin'
        self.mod.mkdir()
        self.bin.mkdir(parents=True)
        shutil.copytree(ROOT / 'tailscale', self.bundle / 'tailscale')
        for file in (self.bundle / 'tailscale/scripts').iterdir():
            if file.is_file():
                file.write_bytes(file.read_bytes().replace(b'#!/system/bin/sh', b'#!/bin/sh'))
                file.chmod(0o755)
        (self.bundle / 'module.prop').write_text('version=2.0.0-beta.1\nversionCode=20000001\n')
        (self.mod / 'module.prop').write_text('version=2.0.0-beta.1\n')
        for name in ['tailscale', 'tailscaled', 'ip', 'nc', 'settings', 'getprop']:
            shutil.copy(ROOT / 'tests/runtime/fake_runtime.py', self.bin / name)
            (self.bin / name).chmod(0o755)
        (self.state / 'config').mkdir(parents=True)
        (self.state / 'run').mkdir()
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.config = (ROOT / 'tailscale/config/module.conf').read_text().replace('127.0.0.1:8088', f'127.0.0.1:{self.port}').replace('SUPERVISOR_INTERVAL=5', 'SUPERVISOR_INTERVAL=1').replace('RESTART_BACKOFF_MAX=60', 'RESTART_BACKOFF_MAX=4')
        self.set_config(self.config)
        self.write_status()
        (self.root / 'prefs.json').write_text(json.dumps({'Hostname': '', 'CorpDNS': False, 'RouteAll': False, 'Persist': {'PrivateNodeKey': 'PRIVATE_SENTINEL'}}))
        (self.root / 'link').touch()
        (self.root / 'addresses').write_text('7: tailscale0 inet 100.100.1.1/32 scope global tailscale0\n')
        (self.root / 'routes').write_text('100.100.1.2 dev tailscale0 table 52 src 100.100.1.1\n')
        self.env = dict(os.environ, BUNDLE_DIR=str(self.bundle), TS_DIR=str(self.state), MODDIR=str(self.mod), FIXTURE_ROOT=str(self.root), PATH=str(self.bin) + ':' + os.environ['PATH'], KST_SHELL='/bin/sh', KST_CLI_TIMEOUT='1', KST_START_TIMEOUT='3', KST_STOP_TIMEOUT='1', KST_LOCK_TIMEOUT='2', KST_STAGED_DIR=str(self.root / 'staged'))
        self.scripts = self.bundle / 'tailscale/scripts'
        self.service = self.scripts / 'tailscale-service'

    def tearDown(self):
        self.run_command('stop', timeout=15)
        for proc in Path('/proc').iterdir():
            if proc.name.isdigit() and int(proc.name) != os.getpid():
                try:
                    if str(self.root).encode() in (proc / 'cmdline').read_bytes():
                        os.kill(int(proc.name), signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass
        self.temp.cleanup()

    def set_config(self, text):
        (self.state / 'config/module.conf').write_text(text)

    def write_status(self, backend='Running', peers=True, **extra):
        status = {'BackendState': backend, 'TailscaleIPs': ['100.100.1.1'], 'Self': {'DNSName': 'fixture.example.ts.net.'}, 'Peer': {'peer': {'TailscaleIPs': ['100.100.1.2']}} if peers else {}, 'Health': []}
        status.update(extra)
        (self.root / 'status.json').write_text(json.dumps(status))

    def run_command(self, command, timeout=15, env=None):
        return subprocess.run(['/bin/sh', str(self.service), command], env=env or self.env, capture_output=True, text=True, timeout=timeout)

    def status(self):
        result = self.run_command('status-json')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def start(self):
        result = self.run_command('start')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def daemon_pid(self):
        return int((self.state / 'run/tailscaled.pid').read_text().splitlines()[0])

    def daemon_environment(self):
        pid = self.daemon_pid()
        entries = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
        return {key.decode(): value.decode() for key, value in
                (item.split(b'=', 1) for item in entries if b'=' in item)}

    def run_control(self, command, timeout=15):
        scripts = self.bundle / 'scripts'
        if not scripts.exists():
            scripts.mkdir()
            for source in (ROOT / 'scripts').glob('*.sh'):
                target = scripts / source.name
                target.write_bytes(source.read_bytes().replace(b'#!/system/bin/sh', b'#!/bin/sh'))
                target.chmod(0o755)
        env = dict(self.env, KST_LEGACY_DIR=str(self.root / 'legacy'),
                   KST_LEGACY_MODULE=str(self.root / 'legacy-module'))
        return subprocess.run(['/bin/sh', str(scripts / 'runtime-control.sh'), command], env=env,
                              capture_output=True, text=True, timeout=timeout)

    def common(self, body):
        return subprocess.run(['/bin/sh', '-c', '. "$BUNDLE_DIR/tailscale/scripts/common.sh"; ' + body], env=self.env, capture_output=True, text=True, timeout=10)

    def busybox_adapter(self, before=''):
        # Ubuntu BusyBox omits flock and nc -z. Use host flock and the same
        # fixture nc as the other tests, but exercise real setsid, awk and timeout.
        adapter = self.bin / 'runtime-busybox'
        adapter.write_text('#!/bin/sh\ncase "$1" in flock|nc) exec "$@" ;; esac\n'
                           + before + f'exec "{shutil.which("busybox")}" "$@"\n')
        adapter.chmod(0o755)
        return str(adapter)

    def test_native_health_rejects_missing_interface(self):
        (self.root / 'link').unlink()
        result = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-tunnel'), 'health'], env=self.env)
        self.assertNotEqual(result.returncode, 0)

    def test_taildrop_uses_persistent_private_directory_in_both_modes(self):
        identity = self.state / 'tailscaled.state'
        identity.write_bytes(b'original identity')
        queued = self.state / 'files/test-uid-1/pending.txt'
        queued.parent.mkdir(parents=True)
        queued.write_bytes(b'pending')
        for mode in ('native', 'userspace'):
            with self.subTest(mode=mode):
                self.set_config(self.config.replace('MODE=native', f'MODE={mode}'))
                for action in ('start', 'stop'):
                    result = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-daemon'), action],
                                            env=self.env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, result.returncode, result.stderr)
                    if action == 'start':
                        pid = (self.state / 'run/tailscaled.pid').read_text().splitlines()[0]
                        argv = Path(f'/proc/{pid}/cmdline').read_bytes().decode().split('\0')
                self.assertIn(f'--state={identity}', argv)
                self.assertIn(f'--statedir={self.state}', argv)
                self.assertEqual('--tun=userspace-networking' in argv, mode == 'userspace')
                self.assertEqual(0o700, self.state.stat().st_mode & 0o777)
                self.assertEqual(b'original identity', identity.read_bytes())
                self.assertEqual(b'pending', queued.read_bytes())

    @unittest.skipUnless(shutil.which('busybox'), 'Install BusyBox for the actual AWK parser regression')
    def test_busybox_json_parser_handles_scalars_and_arrays(self):
        payload = {'BackendState': 'Running', 'flag': True, 'empty': None,
                   'number': 123, 'fraction': 1.25, 'list': [False, None, 4]}
        result = subprocess.run([shutil.which('busybox'), 'awk', '-v', 'action=backend',
                                 '-f', str(self.scripts / 'json.awk')],
                                input=json.dumps(payload), text=True, capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('Running', result.stdout.strip())

    @unittest.skipUnless(shutil.which('mksh'), 'Install mksh for Android descriptor inheritance regression')
    def test_android_mksh_inherits_control_and_supervisor_locks(self):
        env = dict(self.env, KST_SHELL=shutil.which('mksh'))
        try:
            result = subprocess.run([env['KST_SHELL'], str(self.service), 'start'],
                                    env=env, capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired as error:
            self.fail((error.stdout or b'').decode() + (error.stderr or b'').decode())
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn('Bad file descriptor', result.stderr)
        time.sleep(0.5)
        self.assertEqual('running', self.status()['components']['supervisor'])
        stopped = subprocess.run([env['KST_SHELL'], str(self.service), 'stop'],
                                 env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, stopped.returncode, stopped.stdout + stopped.stderr)

    def test_config_is_data_not_shell(self):
        sentinel = self.root / 'INJECTED'
        self.set_config(self.config + f'UNKNOWN=$(touch {sentinel})\n')
        result = self.run_command('start')
        self.assertFalse(sentinel.exists())
        self.assertNotEqual(result.returncode, 0)

    def test_stop_and_disable_work_with_invalid_configuration(self):
        self.start()
        self.set_config('MODE=invalid\n')
        self.assertEqual(self.run_command('stop').returncode, 0)
        self.assertEqual(self.run_command('disable').returncode, 0)
        self.assertTrue((self.mod / 'disable').exists())
        status = self.status()
        self.assertEqual(status['schemaVersion'], 2)
        self.assertEqual(status['lifecycle'], 'disabled')
        self.assertEqual(status['components']['daemon'], 'stopped')

    def test_config_cache_invalidates_after_failed_reload(self):
        # A failed reload must not let a restored file reuse partially parsed values.
        original = self.config
        (self.root / 'original.conf').write_text(original)
        result = self.common('''
          load_config || exit 1
          is_android_runtime() { echo probe >> "$FIXTURE_ROOT/probes"; return 1; }
          load_config || exit 2
          [ ! -e "$FIXTURE_ROOT/probes" ] || exit 3
          printf 'MODE=userspace\nUNKNOWN=bad\n' > "$CONFIG_DIR/module.conf"
          load_config && exit 4
          cp "$FIXTURE_ROOT/original.conf" "$CONFIG_DIR/module.conf"
          load_config || exit 5
          [ "$MODE" = native ] && [ -e "$FIXTURE_ROOT/probes" ]
        ''')
        self.assertEqual(0, result.returncode, result.stderr)

    def test_failed_config_reload_preserves_values_and_omitted_defaults(self):
        original = self.config.replace('MODE=native\n', '').replace('CONTROL_PROXY=\n', '')
        (self.root / 'original.conf').write_text(original)
        for shell in ['/bin/sh', shutil.which('mksh'), shutil.which('busybox')]:
            if not shell:
                continue
            with self.subTest(shell=shell):
                self.set_config(original)
                command = [shell, 'ash'] if Path(shell).name == 'busybox' else [shell]
                result = subprocess.run(command + ['-c', '''
                  . "$BUNDLE_DIR/tailscale/scripts/common.sh"
                  is_android_runtime() { return 0; }
                  load_config || exit 1
                  printf 'MODE=userspace\nCONTROL_PROXY=http://127.0.0.1:9999\nUNKNOWN=bad\n' > "$CONFIG_DIR/module.conf"
                  load_config && exit 2
                  [ "$MODE" = native ] && [ -z "$CONTROL_PROXY" ] || exit 3
                  [ "$TS_FORCE_LINUX_BIND_TO_DEVICE" = true ] || exit 4
                  cp "$FIXTURE_ROOT/original.conf" "$CONFIG_DIR/module.conf"
                  load_config || exit 5
                  [ "$MODE" = native ] && [ -z "$CONTROL_PROXY" ] || exit 6
                  printf 'MODE=userspace\nCONTROL_PROXY=http://127.0.0.1:9999\n' > "$CONFIG_DIR/module.conf"
                  load_config || exit 7
                  [ "$MODE" = userspace ] && [ -z "${TS_FORCE_LINUX_BIND_TO_DEVICE:-}" ] || exit 8
                  cp "$FIXTURE_ROOT/original.conf" "$CONFIG_DIR/module.conf"
                  load_config || exit 9
                  [ "$MODE" = native ] && [ -z "$CONTROL_PROXY" ]
                '''], env=self.env, capture_output=True, text=True, timeout=10)
                self.assertEqual(0, result.returncode, result.stderr)

    def test_cached_liveness_revalidates_changed_records_and_keeps_stop_strict(self):
        self.start()
        result = self.common('''
          cached_owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" '' || exit 1
          cache=$OWNED_SNAPSHOT
          pid_matches() { return 1; }
          cached_owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" "$cache" || exit 2
          owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" && exit 3
          # A syntactically valid but changed record must trigger full revalidation.
          sed -i '3s|.*|/different-executable|' "$DAEMON_PID"
          cached_owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" "$cache" && exit 4
          exit 0
        ''')
        self.assertEqual(0, result.returncode, result.stderr)
        # Restore the record so tearDown can stop the fixture without ambiguity.
        pid = int((self.state / 'run/tailscaled.pid').read_text().splitlines()[0])
        result = self.common(f'write_pid "$DAEMON_PID" {pid} "$TAILSCALED_BIN" "--socket=$SOCKET_FILE"')
        self.assertEqual(0, result.returncode, result.stderr)

    def test_process_starttime_handles_parentheses_and_rejects_zombies(self):
        import sys
        proc = subprocess.Popen(
            [sys.executable, '-c', 'import ctypes, time; '
             'ctypes.CDLL(None).prctl(15, b"name ) with )"); '
             'print("ready", flush=True); time.sleep(30)'],
            stdout=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual('ready\n', proc.stdout.readline())
            expected = Path(f'/proc/{proc.pid}/stat').read_text().rsplit(') ', 1)[1].split()[19]
            result = self.common(f'process_starttime {proc.pid}')
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, result.stdout.strip())
            proc.terminate()
            deadline = time.monotonic() + 3
            while Path(f'/proc/{proc.pid}/stat').read_text().rsplit(') ', 1)[1].split()[0] != 'Z':
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.assertNotEqual(0, self.common(f'process_starttime {proc.pid}').returncode)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()

    def test_idle_supervisor_skips_repeated_summary_work_and_directory_writes(self):
        scripts = self.bundle / 'scripts'
        scripts.mkdir()
        (scripts / 'status-summary.sh').write_text('#!/bin/sh\necho summary >> "$FIXTURE_ROOT/summaries"\n')
        (scripts / 'hot-finalize.sh').write_text('#!/bin/sh\necho finalize >> "$FIXTURE_ROOT/finalizations"\n')
        self.start()
        deadline = time.monotonic() + 3
        while not (self.root / 'summaries').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue((self.root / 'summaries').exists())
        # Startup permission/lock setup has completed. Record persistent changes.
        time.sleep(0.3)
        before = {path: path.stat().st_ctime_ns for path in
                  [self.state, self.state / 'run', self.state / 'logs', self.state / 'config',
                   self.state / 'run/control.lock']}
        time.sleep(2.2)
        self.assertEqual(['summary'], (self.root / 'summaries').read_text().splitlines())
        self.assertFalse((self.root / 'finalizations').exists())
        self.assertEqual(before, {path: path.stat().st_ctime_ns for path in before})
        (self.mod / 'update').touch()
        deadline = time.monotonic() + 3
        while not (self.root / 'finalizations').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue((self.root / 'finalizations').exists())
        time.sleep(1.2)
        self.assertEqual(['finalize'], (self.root / 'finalizations').read_text().splitlines())

    def test_manager_disable_is_detected_without_restarting_on_enable(self):
        self.start()
        (self.mod / 'disable').touch()
        deadline = time.monotonic() + 6
        while self.status()['components']['supervisor'] == 'running' and time.monotonic() < deadline:
            time.sleep(0.1)
        status = self.status()
        self.assertEqual('disabled', status['lifecycle'])
        self.assertTrue(all(value == 'stopped' for value in status['components'].values()))
        self.assertEqual('disabled', (self.state / 'run/lifecycle').read_text().strip())
        (self.mod / 'disable').unlink()
        time.sleep(1.2)
        self.assertEqual('stopped', self.status()['components']['daemon'])

    def test_in_progress_migration_blocks_start_and_is_visible(self):
        (self.state / 'migration.pending').mkdir()
        (self.state / 'tailscaled.state').write_text('IMPORTED')
        self.assertEqual(self.status()['lifecycle'], 'migration-required')
        self.assertNotEqual(self.run_command('start').returncode, 0)
        self.assertFalse((self.root / 'starts').exists())

    def test_migration_origin_prevents_pending_fresh_defaults_rewrite(self):
        (self.state / 'tailscaled.state').write_text('IMPORTED')
        (self.state / 'migration-origin').touch()
        (self.state / 'migration-awaiting-enable').touch()
        (self.state / 'fresh-defaults.pending').touch()
        self.assertIn('migrat', json.dumps(self.status()['diagnostics']).lower())
        self.start()
        self.assertFalse((self.root / 'sets').exists())

    def test_pid_starttime_prevents_reused_pid_termination(self):
        proc = subprocess.Popen(['/bin/sleep', '30'])
        try:
            pidfile = self.state / 'run/foreign.pid'
            result = self.common(f'write_pid "{pidfile}" {proc.pid} /bin/sleep; sed -i "2s/.*/1/" "{pidfile}"; stop_owned "{pidfile}" /bin/sleep')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait()

    def test_failed_owned_stop_retains_record_and_returns_failure(self):
        proc = subprocess.Popen(['/bin/sleep', '30'])
        try:
            pidfile = self.state / 'run/foreign.pid'
            result = self.common(f'write_pid "{pidfile}" {proc.pid} /bin/sleep; kill() {{ return 1; }}; stop_owned "{pidfile}" /bin/sleep')
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(pidfile.exists())
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait()

    def test_failed_identity_check_retains_live_process_record(self):
        proc = subprocess.Popen(['/bin/sleep', '30'])
        try:
            pidfile = self.state / 'run/foreign.pid'
            result = self.common(f'write_pid "{pidfile}" {proc.pid} /bin/sleep; '
                                 'pid_matches() { return 1; }; '
                                 f'stop_owned "{pidfile}" /bin/sleep')
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(pidfile.exists())
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait()

    def check_hung_argument_reader(self, shell):
        self.start()
        busybox = self.busybox_adapter(
            'if [ "$1" = awk ] && [ "$3" = "$BUNDLE_DIR/tailscale/scripts/process-args.awk" ]; then\n'
            '  echo $$ > "$FIXTURE_ROOT/argument-reader.pid"\n'
            '  exec sleep 30\n'
            'fi\n'
        )
        env = dict(self.env, KST_BUSYBOX=busybox)
        command = '. "$BUNDLE_DIR/tailscale/scripts/common.sh"; with_control_lock stop_owned "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE"'
        started = time.monotonic()
        check = subprocess.Popen([shell, '-c', command], env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            record = self.root / 'argument-reader.pid'
            deadline = time.monotonic() + 3
            while not record.exists() and check.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(record.exists())
            reader = int(record.read_text())
            self.assertFalse(Path(f'/proc/{reader}/fd/9').exists())
            stdout, stderr = check.communicate(timeout=4)
            self.assertNotEqual(0, check.returncode, stdout + stderr)
            self.assertLess(time.monotonic() - started, 4)
            # Ambiguous live identity must not be killed or lose its ownership record.
            self.assertTrue((self.state / 'run/tailscaled.pid').exists())
            self.assertEqual('running', self.status()['components']['daemon'])
            self.assertEqual(0, self.common('with_control_lock true').returncode)
        finally:
            if check.poll() is None:
                check.kill()
                check.communicate()

    @unittest.skipUnless(shutil.which('busybox'), 'BusyBox required')
    def test_hung_argument_reader_drops_lock_and_stop_returns_failure(self):
        self.check_hung_argument_reader('/bin/sh')

    @unittest.skipUnless(shutil.which('busybox') and shutil.which('mksh'), 'BusyBox and mksh required')
    def test_mksh_hung_argument_reader_drops_lock_and_stop_returns_failure(self):
        self.check_hung_argument_reader(shutil.which('mksh'))

    def test_stop_does_not_call_path_tr_for_process_arguments(self):
        self.start()
        # A PATH-selected Toybox tr must never be used on the daemon's cmdline.
        tr = self.bin / 'tr'
        tr.write_text('#!/bin/sh\necho used > "$FIXTURE_ROOT/unexpected-tr"\nexit 99\n')
        tr.chmod(0o755)
        stopped = self.run_command('stop')
        self.assertEqual(0, stopped.returncode, stopped.stdout + stopped.stderr)
        self.assertFalse((self.root / 'unexpected-tr').exists())

    def test_unverified_live_daemon_preserves_socket_and_blocks_restart(self):
        self.assertEqual(self.run_command('start').returncode, 0)
        self.common('stop_owned "$SUPERVISOR_PID" "$SUPERVISOR_SCRIPT"')
        pidfile = self.state / 'run/tailscaled.pid'
        original = pidfile.read_text()
        lines = original.splitlines()
        lines[3] = '/different-generation/tailscaled'
        pidfile.write_text('\n'.join(lines) + '\n')
        sock = self.state / 'run/tailscaled.sock'
        self.assertTrue(sock.exists())
        before = (self.root / 'starts').read_text()
        try:
            stop = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-daemon'), 'stop'],
                                  env=self.env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(stop.returncode, 0)
            self.assertTrue(pidfile.exists())
            self.assertTrue(sock.exists())
            start = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-daemon'), 'start'],
                                   env=self.env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(start.returncode, 0)
            self.assertTrue(sock.exists())
            self.assertEqual(before, (self.root / 'starts').read_text())
        finally:
            pidfile.write_text(original)

    def test_stop_failure_propagates_and_restart_does_not_start(self):
        daemon = self.scripts / 'tailscale-daemon'
        daemon.write_text('#!/bin/sh\ncase "$1" in stop) exit 9;; *) touch "$FIXTURE_ROOT/restarted";; esac\n')
        self.assertNotEqual(self.run_command('stop').returncode, 0)
        self.assertEqual((self.state / 'run/lifecycle').read_text().strip(), 'failed')
        self.assertNotEqual(self.run_command('restart').returncode, 0)
        self.assertFalse((self.root / 'restarted').exists())

    def test_lock_rejects_spoofed_inheritance_and_is_bounded(self):
        lock = self.state / 'run/control.lock'
        with lock.open('w') as handle:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = self.common('KST_LOCK_HELD=1; export KST_LOCK_HELD; with_control_lock true')
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertIn('lock', result.stderr.lower())

    def test_disabled_marker_does_not_start_daemon(self):
        (self.mod / 'disable').touch()
        self.assertNotEqual(self.run_command('start').returncode, 0)
        self.assertFalse((self.root / 'starts').exists())

    def test_duplicate_concurrent_start_is_singleton_and_stop_is_bounded(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.run_command('start'), range(2)))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len((self.root / 'starts').read_text().splitlines()), 1)
        started = time.monotonic()
        self.assertEqual(self.run_command('stop').returncode, 0)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(self.status()['components']['daemon'], 'stopped')

    def test_activation_inherited_lock_start_and_background_fd_close(self):
        result = self.common('with_control_lock "$BUNDLE_DIR/tailscale/scripts/tailscale-service" start')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.common('with_control_lock true')
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ['supervisor.pid', 'tailscaled.pid', 'web.pid']:
            pid = (self.state / 'run' / name).read_text().splitlines()[0]
            self.assertFalse(Path('/proc') .joinpath(pid, 'fd/9').exists(), name)

    def test_only_supervisor_holds_singleton_lock(self):
        self.start()
        time.sleep(0.3)
        supervisor = (self.state / 'run/supervisor.pid').read_text().splitlines()[0]
        holders = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if any(fd.resolve() == self.state / 'run/supervisor.lock' for fd in (proc / 'fd').iterdir()):
                    holders.append(proc.name)
            except OSError:
                pass
        self.assertEqual(holders, [supervisor])

    def test_background_processes_survive_callers_process_group_termination(self):
        ready = self.root / 'caller-ready'
        caller = subprocess.Popen(
            ['/bin/sh', '-c', '"$KST_SHELL" "$1" start || exit; : > "$2"; sleep 30',
             'test-caller', str(self.service), str(ready)],
            env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 10
            while not ready.exists() and caller.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists(), 'Caller failed to start runtime')
            for name in ['supervisor', 'tailscaled', 'web', 'tailscaled-log', 'web-log']:
                pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
                self.assertEqual(pid, os.getsid(pid), name)
                self.assertEqual(pid, os.getpgid(pid), name)
                self.assertNotEqual(caller.pid, os.getsid(pid), name)
                self.assertFalse(Path(f'/proc/{pid}/fd/9').exists(), name)
            os.killpg(caller.pid, signal.SIGKILL)
            caller.wait(timeout=3)
            status = self.status()
            for name in ['supervisor', 'daemon', 'web']:
                self.assertEqual('running', status['components'][name], name)
        finally:
            if caller.poll() is None:
                os.killpg(caller.pid, signal.SIGKILL)
                caller.wait(timeout=3)

    def test_forking_setsid_reports_actual_owned_pids(self):
        # Some setsid implementations fork when invoked as a group leader.
        wrapper = self.bin / 'setsid'
        wrapper.write_text('#!/usr/bin/env python3\nimport subprocess, sys\n'
                           'subprocess.Popen(sys.argv[1:], start_new_session=True)\n')
        wrapper.chmod(0o755)
        self.start()
        status = self.status()
        for name in ['supervisor', 'daemon', 'web']:
            self.assertEqual('running', status['components'][name], name)
        for name in ['supervisor', 'tailscaled', 'web']:
            pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
            self.assertEqual(pid, os.getsid(pid), name)
        self.assertEqual(0, self.run_command('stop').returncode)
        self.assertEqual('stopped', self.status()['components']['daemon'])

    def test_timed_out_launch_cannot_start_after_stop_or_replacement(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace(
            'escape_app_cgroups "$$"', '''
if [ "$name" = tailscaled ] && [ -f "$FIXTURE_ROOT/delay-launch" ]; then
  rm -f "$FIXTURE_ROOT/delay-launch"
  sleep 3
fi
escape_app_cgroups "$$"'''))
        (self.root / 'delay-launch').touch()
        env = dict(self.env, KST_START_TIMEOUT='2')
        result = self.run_command('start', env=env)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / 'delay-launch').exists(), 'Timeout must reach the delayed daemon')
        self.assertEqual(0, self.run_command('stop').returncode)
        self.assertFalse((self.state / 'run/tailscaled.pid').exists())
        self.start()
        pid = (self.state / 'run/tailscaled.pid').read_text()
        time.sleep(3.2)
        self.assertEqual(1, len((self.root / 'starts').read_text().splitlines()))
        self.assertEqual(pid, (self.state / 'run/tailscaled.pid').read_text())
        self.assertEqual(0, self.run_command('stop').returncode)
        self.assertFalse((self.state / 'run/tailscaled.sock').exists())

    def test_supervisor_launch_timeout_rolls_back_started_components(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace(
            'escape_app_cgroups "$$"', 'if [ "$name" = supervisor ]; then sleep 3; fi\nescape_app_cgroups "$$"'))
        result = self.run_command('start', env=dict(self.env, KST_START_TIMEOUT='2'))
        self.assertNotEqual(0, result.returncode)
        time.sleep(3.2)
        status = self.status()
        self.assertEqual('failed', status['lifecycle'])
        for name in ['supervisor', 'daemon', 'web']:
            self.assertEqual('stopped', status['components'][name], name)
        self.assertEqual([], list((self.state / 'run').glob('*.launch*')))

    def test_supervisor_must_hold_singleton_lock_before_start_succeeds(self):
        import fcntl
        supervisor = self.scripts / 'tailscale-supervisor'
        supervisor.write_text(supervisor.read_text().replace('flock_command -n 8', 'sleep 0.4\nflock_command -n 8'))
        with (self.state / 'run/supervisor.lock').open('w') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = self.run_command('start')
            self.assertNotEqual(0, result.returncode, result.stdout)
            status = self.status()
            self.assertEqual('failed', status['lifecycle'])
            for name in ['supervisor', 'daemon', 'web']:
                self.assertEqual('stopped', status['components'][name], name)
        self.start()

    def test_late_setsid_child_cannot_join_a_new_launch_attempt(self):
        (self.root / 'delayed-launch.py').write_text('''import os, subprocess, sys, time
from pathlib import Path
root = Path(os.environ['FIXTURE_ROOT'])
deadline = time.monotonic() + 10
while not (root / 'release-launch').exists():
    if time.monotonic() >= deadline:
        sys.exit(1)
    time.sleep(0.01)
result = subprocess.run(sys.argv[1:])
(root / 'late-finished').touch()
sys.exit(result.returncode)
''')
        wrapper = self.bin / 'setsid'
        wrapper.write_text('''#!/usr/bin/env python3
import os, subprocess, sys
from pathlib import Path
root = Path(os.environ['FIXTURE_ROOT'])
marker = root / 'delay-launch'
command = sys.argv[1:]
if 'tailscaled' in command and marker.exists():
    marker.unlink()
    command = [sys.executable, str(root / 'delayed-launch.py'), *command]
subprocess.Popen(command, start_new_session=True)
''')
        wrapper.chmod(0o755)
        (self.root / 'delay-launch').touch()
        result = self.run_command('start', env=dict(self.env, KST_START_TIMEOUT='2'))
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / 'delay-launch').exists(), 'Timeout must reach the delayed daemon')
        self.assertEqual(0, self.run_command('stop').returncode)
        self.start()
        (self.root / 'release-launch').touch()
        deadline = time.monotonic() + 5
        while not (self.root / 'late-finished').exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue((self.root / 'late-finished').exists())
        self.assertEqual(1, len((self.root / 'starts').read_text().splitlines()))
        self.assertEqual([], list((self.state / 'run').glob('*.launch*')))

    def test_accepted_but_stalled_exec_is_cancelled(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace(
            'case "$mode" in', 'if [ "$name" = tailscaled ]; then sleep 3; fi\ncase "$mode" in'))
        result = self.run_command('start')
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(0, self.run_command('stop').returncode)
        time.sleep(3.2)
        self.assertFalse((self.root / 'starts').exists())
        self.assertEqual([], list((self.state / 'run').glob('*.launch*')))

    def test_stop_cancels_launch_after_controller_is_killed(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace('case "$mode" in', '''
if [ "$name" = tailscaled ]; then
  : > "$FIXTURE_ROOT/accepted"
  sleep 3
fi
case "$mode" in'''))
        caller = subprocess.Popen(['/bin/sh', str(self.service), 'start'], env=self.env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True)
        try:
            deadline = time.monotonic() + 5
            while not (self.root / 'accepted').exists() and time.monotonic() < deadline:
                self.assertIsNone(caller.poll(), 'Controller exited before launcher acceptance')
                time.sleep(0.01)
            self.assertTrue((self.root / 'accepted').exists())
            os.killpg(caller.pid, signal.SIGKILL)
            caller.wait(timeout=3)
            self.assertEqual(0, self.run_command('stop').returncode)
            time.sleep(3.2)
            self.assertFalse((self.root / 'starts').exists())
            self.assertEqual([], list((self.state / 'run').glob('*.launch*')))
        finally:
            if caller.poll() is None:
                os.killpg(caller.pid, signal.SIGKILL)
                caller.wait(timeout=3)

    def test_pending_launch_cancellation_rejects_reused_pid(self):
        sleeper = subprocess.Popen(['sleep', '30'])
        try:
            handoff = self.state / 'run/tailscaled.launch.stale'
            handoff.mkdir()
            (handoff / 'owner').write_text(f'{sleeper.pid}\n1\n')
            result = self.run_command('stop')
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIsNone(sleeper.poll())
            self.assertFalse(handoff.exists())
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=3)

    def test_pending_launch_retains_ownership_if_cancellation_fails(self):
        sleeper = subprocess.Popen(['sleep', '30'])
        try:
            result = self.common(f'''
              handoff="$RUN_DIR/tailscaled.launch.blocked"
              mkdir "$handoff"
              printf '%s\\n' {sleeper.pid} "$(process_starttime {sleeper.pid})" "$(boot_id)" > "$handoff/owner"
              pending_identity() {{ return 0; }}
              kill() {{ touch "$FIXTURE_ROOT/signal"; return 1; }}
              cancel_background "$handoff" && exit 1
              [ -f "$FIXTURE_ROOT/signal" ] && [ -f "$handoff/owner" ] && [ -f "$handoff/cancelled" ]
            ''')
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIsNone(sleeper.poll())
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=3)

    def test_pending_launch_without_boot_id_only_discards_dead_owner(self):
        handoff = self.state / 'run/tailscaled.launch.restricted'
        handoff.mkdir()
        (handoff / 'accepted').touch()
        cancel = '''
            boot_id() { return 1; }
            pending_identity() { return 0; }
            kill() { touch "$FIXTURE_ROOT/signal"; return 1; }
            cancel_background "$RUN_DIR/tailscaled.launch.restricted"
        '''
        with subprocess.Popen(['sleep', '30']) as sleeper:
            try:
                start = Path(f'/proc/{sleeper.pid}/stat').read_text().split()[21]
                (handoff / 'owner').write_text(f'{sleeper.pid}\n{start}\nunavailable\n')
                self.assertNotEqual(0, self.common(cancel).returncode)
                self.assertTrue(handoff.exists())
                self.assertFalse((self.root / 'signal').exists())
            finally:
                sleeper.terminate()
        result = self.common(cancel)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(handoff.exists())
        self.assertFalse((self.root / 'signal').exists())

    def test_pending_launch_requires_matching_boot_and_command_before_signal(self):
        with subprocess.Popen(['sleep', '30']) as sleeper:
            try:
                for boot, retained in [('00000000-0000-0000-0000-000000000000', False),
                                       (Path('/proc/sys/kernel/random/boot_id').read_text().strip(), True)]:
                    with self.subTest(boot=boot):
                        handoff = self.state / 'run/tailscaled.launch.foreign'
                        handoff.mkdir()
                        (handoff / 'accepted').touch()
                        start = Path(f'/proc/{sleeper.pid}/stat').read_text().split()[21]
                        (handoff / 'owner').write_text(f'{sleeper.pid}\n{start}\n{boot}\n')
                        result = self.common('kill() { touch "$FIXTURE_ROOT/signal"; return 1; }; '
                                             'cancel_background "$RUN_DIR/tailscaled.launch.foreign"')
                        self.assertFalse((self.root / 'signal').exists())
                        self.assertEqual(retained, result.returncode != 0, result.stderr)
                        self.assertEqual(retained, handoff.exists())
            finally:
                sleeper.terminate()

    def test_accepted_launch_with_unreadable_owner_blocks_replacement(self):
        handoff = self.state / 'run/tailscaled.launch.damaged'
        handoff.mkdir()
        (handoff / 'accepted').touch()
        for owner in (None, '', '33\n', 'bad\n123\n'):
            with self.subTest(owner=owner):
                if owner is not None:
                    (handoff / 'owner').write_text(owner)
                result = self.run_command('stop')
                self.assertNotEqual(0, result.returncode)
                self.assertTrue((handoff / 'cancelled').exists())
        self.assertNotEqual(0, self.run_command('start').returncode)
        self.assertFalse((self.root / 'starts').exists())

    @unittest.skipUnless(shutil.which('busybox'), 'Install BusyBox for its setsid launcher')
    def test_busybox_setsid_detaches_runtime_and_restarted_web(self):
        self.env['KST_BUSYBOX'] = self.busybox_adapter()
        self.start()
        self.assertEqual(0, self.run_command('web-restart').returncode)
        for name in ['supervisor', 'tailscaled', 'web', 'tailscaled-log', 'web-log']:
            pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
            self.assertEqual(pid, os.getsid(pid), name)
            self.assertEqual(pid, os.getpgid(pid), name)

    def test_unavailable_setsid_logs_warning_and_still_starts(self):
        launcher = self.scripts / 'tailscale-launch'
        # Exercise the missing-utility branch without removing host utilities.
        launcher.write_text(launcher.read_text().replace(
            'elif command -v setsid >/dev/null 2>&1; then', 'elif false; then'))
        self.env['KST_BUSYBOX'] = str(self.bin / 'missing-busybox')
        self.start()
        self.assertEqual('running', self.status()['components']['supervisor'])
        self.assertIn('setsid unavailable', (self.state / 'logs/supervisor.log').read_text())

    def test_detached_start_uses_pinned_engine_with_legacy_override(self):
        legacy = self.state / 'engines/previous'
        (legacy / 'bin').mkdir(parents=True)
        (legacy / 'engine-version').write_text('v1.104.2\n')
        (self.state / 'engine-current').symlink_to(legacy)
        shutil.copy(ROOT / 'files/VERSION.txt', self.bundle / 'engine-version')
        self.start()
        for record, binary in [('tailscaled', 'tailscaled'), ('web', 'tailscale')]:
            pid = (self.state / f'run/{record}.pid').read_text().splitlines()[0]
            self.assertIn(str(self.bin / binary).encode(), Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0'))
        self.assertEqual('running', self.status()['components']['supervisor'])
        self.assertEqual(legacy, (self.state / 'engine-current').resolve())

    def test_launch_preserves_unrelated_environment_and_records_context(self):
        inherited = {key: '/data/user/0/test.manager/cache' for key in
                     ['HOME', 'TEMP', 'TMP', 'XDG_CACHE_HOME']}
        self.env.update(inherited)
        self.start()
        for name in ['supervisor', 'tailscaled', 'web']:
            pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
            environment = dict(item.split(b'=', 1) for item in
                               Path(f'/proc/{pid}/environ').read_bytes().split(b'\0') if b'=' in item)
            for key, value in inherited.items():
                self.assertEqual(value.encode(), environment[key.encode()])
        log = (self.state / 'logs/supervisor.log').read_text()
        for name in ['supervisor', 'tailscaled', 'web']:
            self.assertIn(f'Launch {name} pid=', log)
        self.assertIn('cgroups=', log)

    @unittest.skipUnless(shutil.which('mksh'), 'Android shell regression requires mksh')
    def test_supervisor_survives_removal_of_installer_temp_directory(self):
        installer = self.root / 'installer'
        installer.mkdir()
        env = dict(self.env, KST_SHELL=shutil.which('mksh'), TMPDIR=str(installer))
        result = subprocess.run(['/bin/sh', str(self.service), 'start'], env=env,
                                cwd=installer, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, result.returncode, result.stderr)
        installer.rmdir()
        record = self.state / 'run/supervisor.pid'
        supervisor = record.read_text()
        # Exercise more than one /proc/stat here-document after the installer exits.
        time.sleep(2.4)
        self.assertEqual('running', self.status()['components']['supervisor'])
        self.assertEqual(supervisor, record.read_text())
        for component in ('supervisor', 'tailscaled', 'web', 'tailscaled-log', 'web-log'):
            pid = (self.state / f'run/{component}.pid').read_text().splitlines()[0]
            proc = Path('/proc') / pid
            self.assertEqual(self.state, (proc / 'cwd').resolve())
            self.assertIn(f'TMPDIR={self.state}/run'.encode(), (proc / 'environ').read_bytes().split(b'\0'))
        self.assertEqual(0o700, (self.state / 'run').stat().st_mode & 0o777)

    def test_orphaned_supervisor_pass_cannot_stop_new_runtime(self):
        import fcntl
        self.env['KST_LOCK_TIMEOUT'] = '10'
        self.start()
        supervisor = int((self.state / 'run/supervisor.pid').read_text().splitlines()[0])
        lock = self.state / 'run/control.lock'
        with lock.open('w') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            child = None
            deadline = time.monotonic() + 3
            while child is None and time.monotonic() < deadline:
                children = Path(f'/proc/{supervisor}/task/{supervisor}/children').read_text().split()
                for pid in children:
                    try:
                        if b'tailscale-supervisor' in Path(f'/proc/{pid}/cmdline').read_bytes():
                            child = int(pid)
                            break
                    except OSError:
                        pass
                time.sleep(0.02)
            self.assertIsNotNone(child, 'Supervisor did not enter its blocked control pass')
            os.kill(supervisor, signal.SIGKILL)
            (self.state / 'run/supervisor.pid').unlink()
            (self.state / 'run/wanted').write_text('0\n')
        time.sleep(0.6)
        self.assertTrue((self.state / 'run/tailscaled.sock').exists(),
                        'An orphaned supervisor pass removed the live daemon socket')
        self.assertEqual('running', self.status()['components']['daemon'])

    def test_truthful_status_address_routes_health_and_secret_projection(self):
        self.start()
        status = self.status()
        self.assertEqual(status['schemaVersion'], 2)
        self.assertEqual(status['components']['dataPlane'], 'running')
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(status))
        self.assertIsNone(status['runtime']['stagedVersion'])
        (self.root / 'addresses').write_text('')
        status = self.status()
        self.assertEqual(status['lifecycle'], 'degraded')
        self.assertEqual(status['components']['dataPlane'], 'stopped')
        (self.root / 'addresses').write_text('7: tailscale0 inet 100.100.1.1/32 scope global tailscale0\n')
        (self.root / 'routes').write_text('100.100.1.2 via 192.0.2.1 dev foreign0\n')
        self.assertEqual(self.status()['components']['dataPlane'], 'stopped')
        self.write_status(Health=['Fixture upstream warning'])
        self.assertIn('Fixture upstream warning', json.dumps(self.status()))

    def test_needs_login_is_not_daemon_crash_or_peer_route_requirement(self):
        self.write_status(backend='NeedsLogin')
        (self.root / 'routes').write_text('')
        self.start()
        status = self.status()
        self.assertEqual(status['components']['daemon'], 'running')
        self.assertEqual(status['components']['dataPlane'], 'unknown')
        self.assertIn('login', json.dumps(status['diagnostics']).lower())
        time.sleep(2)
        self.assertEqual(len((self.root / 'starts').read_text().splitlines()), 1)

    def test_android_login_reports_loopback_dns_failure_from_daemon_log(self):
        self.write_status(backend='NeedsLogin', peers=False)
        (self.root / 'android-runtime').touch()
        (self.state / 'logs').mkdir(exist_ok=True)
        (self.state / 'logs/tailscaled.log').write_text(
            'lookup controlplane.tailscale.com on [::1]:53: read udp: connection refused\n'
        )
        self.start()
        diagnostics = {item['code']: item for item in self.status()['diagnostics']}
        self.assertIn('android-resolver-unavailable', diagnostics)
        self.assertIn('DNS', diagnostics['android-resolver-unavailable']['message'])

    def test_android_native_uses_interface_binding_without_mark_route_dependency(self):
        self.write_status(backend='NeedsLogin', peers=False)
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        diagnostics = {item['code']: item for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', diagnostics)
        environment = json.loads((self.root / 'daemon-environment.json').read_text())
        self.assertEqual('true', environment['bind'])
        calls_file = self.root / 'ip-calls'
        calls = calls_file.read_text().splitlines() if calls_file.exists() else []
        self.assertNotIn('route get 1.1.1.1 mark 0x80000', calls)
        self.assertFalse(any(' route add ' in f' {call} ' or ' route replace ' in f' {call} '
                             for call in calls))

    def test_non_android_keeps_upstream_socket_selection(self):
        self.start()
        environment = json.loads((self.root / 'daemon-environment.json').read_text())
        self.assertIsNone(environment['bind'])

    def test_running_android_does_not_treat_mark_probe_as_login_failure(self):
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        codes = {item['code'] for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', codes)

    def test_authenticated_android_starting_does_not_report_login_route_failure(self):
        self.write_status(backend='Starting', peers=False)
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        codes = {item['code'] for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', codes)

    def test_android_no_state_during_startup_does_not_report_route_failure(self):
        self.write_status(backend='NoState', peers=False)
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        codes = {item['code'] for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', codes)

    def test_cli_timeout_and_malformed_json_are_visible(self):
        self.start()
        (self.root / 'cli-hang').touch()
        started = time.monotonic()
        status = self.status()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(status['tailscale'])
        self.assertEqual(status['lifecycle'], 'degraded')
        self.assertTrue(status['diagnostics'])
        (self.root / 'cli-hang').unlink()
        (self.root / 'status.json').write_text('{"BackendState":"Running",broken}')
        self.assertIsNone(self.status()['tailscale'])

    def test_fresh_defaults_before_login_and_imported_prefs_untouched(self):
        self.write_status(backend='NeedsLogin', peers=False)
        self.start()
        sets = (self.root / 'sets').read_text()
        for argument in ['--accept-dns=false', '--accept-routes=false', '--exit-node=', '--advertise-routes=', '--hostname=fixture-phone']:
            self.assertIn(argument, sets)
        self.run_command('stop')
        (self.root / 'sets').unlink()
        self.start()
        self.assertFalse((self.root / 'sets').exists())

    def test_existing_identity_never_rewrites_preferences(self):
        (self.state / 'tailscaled.state').write_text('IMPORTED')
        (self.root / 'prefs.json').write_text(json.dumps({'Hostname': 'admin-name', 'CorpDNS': True, 'RouteAll': True}))
        self.start()
        self.assertFalse((self.root / 'sets').exists())
        self.assertIn('dns', json.dumps(self.status()['diagnostics']).lower())

    def test_unusable_display_name_falls_back_to_android_product(self):
        (self.root / 'device-name').write_text('***')
        self.start()
        self.assertIn('--hostname=fixture-product', (self.root / 'sets').read_text())

    def test_enable_failure_preserves_enabled_intent(self):
        (self.mod / 'disable').touch()
        (self.root / 'daemon-fail').touch()
        self.assertNotEqual(self.run_command('enable').returncode, 0)
        self.assertFalse((self.mod / 'disable').exists())
        self.assertEqual(self.status()['lifecycle'], 'failed')

    def test_crash_recovery_backoff_and_no_foreign_network_mutation(self):
        self.start()
        pid = int((self.state / 'run/tailscaled.pid').read_text().splitlines()[0])
        (self.root / 'daemon-fail').touch()
        os.kill(pid, signal.SIGKILL)
        time.sleep(8)
        starts = list(map(float, (self.root / 'starts').read_text().splitlines()))
        self.assertGreaterEqual(len(starts), 3)
        gaps = [b - a for a, b in zip(starts[1:], starts[2:])]
        self.assertGreaterEqual(gaps[-1], 1.8)
        self.assertLessEqual(len(starts), 5)
        (self.root / 'daemon-fail').unlink()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.status()['components']['daemon'] == 'running':
                break
            time.sleep(0.3)
        self.assertEqual(self.status()['components']['daemon'], 'running')
        calls = (self.root / 'ip-calls').read_text()
        self.assertNotRegex(calls, r'\b(flush|replace|del)\b')

    def test_logs_are_bounded_and_redacted(self):
        (self.state / 'logs').mkdir()
        (self.state / 'logs/tailscaled.log').write_text(('https://login.tailscale.com/a/SECRET tskey-auth-SECRET privkey:SECRET\n' * 20000))
        result = self.run_command('logs')
        self.assertEqual(result.returncode, 0)
        self.assertLess(len(result.stdout), 40000)
        self.assertNotIn('SECRET', result.stdout)

    def test_log_writer_has_a_real_disk_limit(self):
        target = self.state / 'logs/fixture.log'
        target.parent.mkdir()
        result = subprocess.run(['awk', '-v', 'destination=' + str(target), '-f', str(self.scripts / 'log-filter.awk')], input=('x' * 1000 + '\n') * 1000, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(target.stat().st_size, 262144)

    def test_json_escape_round_trips_control_characters(self):
        value = 'quote " slash \\ tab\t cr\r newline\nend'
        result = self.common("json_escape '" + value + "'")
        self.assertEqual(json.loads('"' + result.stdout + '"'), value)

    def test_json_parser_rejects_duplicate_keys_and_malformed_literals(self):
        for text in ['{"BackendState":"Running","BackendState":"Stopped"}', '{"BackendState":"Running","x":01}', '{"BackendState":"Running","x":[1,]}', '{"BackendState":"Running"} garbage']:
            result = subprocess.run(['awk', '-v', 'action=status', '-f', str(self.scripts / 'json.awk')], input=text, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0, text)

    def test_busybox_applets_are_used_when_provided(self):
        busybox = self.bin / 'busybox'
        busybox.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$FIXTURE_ROOT/applets"\nexec "$@"\n')
        busybox.chmod(0o755)
        self.env['KST_BUSYBOX'] = str(busybox)
        self.start()
        self.assertIn('awk', (self.root / 'applets').read_text().splitlines())

    def test_enable_then_concurrent_start_stop_preserves_singleton(self):
        self.start()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.run_command, ['start', 'stop']))
        self.assertTrue(all(result.returncode == 0 for result in results), [(result.returncode, result.stdout, result.stderr) for result in results])
        live = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if str(self.bin / 'tailscaled').encode() in (proc / 'cmdline').read_bytes():
                    live.append(proc.name)
            except OSError:
                pass
        self.assertLessEqual(len(live), 1)

    def test_lan_mode_commands_persist_status_and_preserve_config(self):
        commented = '# local LAN preference\n' + self.config + '# keep trailing comment\n'
        self.set_config(commented)
        self.assertEqual('auto', self.status()['lanMode'])
        self.start()
        environment = self.daemon_environment()
        self.assertEqual('tailscale0', environment.get('KST_LOCAL_LAN_TUN'))
        self.assertEqual('auto', environment.get('KST_LAN_MODE'))
        pid = self.daemon_pid()
        result = self.run_command('lan-local')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        override = self.state / 'config/lan-mode'
        self.assertEqual('local\n', override.read_text())
        self.assertEqual(0o600, override.stat().st_mode & 0o777)
        self.assertEqual(commented, (self.state / 'config/module.conf').read_text())
        self.assertEqual('local', self.status()['lanMode'])
        self.assertNotEqual(pid, self.daemon_pid())
        environment = self.daemon_environment()
        self.assertEqual('tailscale0', environment.get('KST_LOCAL_LAN_TUN'))
        self.assertEqual('local', environment.get('KST_LAN_MODE'))
        # Idempotent same value: no rewrite and no restart.
        pid = self.daemon_pid()
        starts = len((self.root / 'starts').read_text().splitlines())
        before = (override.stat().st_mtime_ns, override.read_text())
        result = self.run_command('lan-local')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(before, (override.stat().st_mtime_ns, override.read_text()))
        self.assertEqual(pid, self.daemon_pid())
        self.assertEqual(starts, len((self.root / 'starts').read_text().splitlines()))
        # Run through the shared controller dispatch while the service is live.
        result = self.run_control('lan-auto')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual('auto\n', override.read_text())
        self.assertEqual('auto', self.status()['lanMode'])
        environment = self.daemon_environment()
        self.assertEqual('tailscale0', environment.get('KST_LOCAL_LAN_TUN'))
        self.assertEqual('auto', environment.get('KST_LAN_MODE'))
        # Persist through runtime-control while stopped without starting the service.
        stopped = self.run_command('stop')
        self.assertEqual(0, stopped.returncode, stopped.stdout + stopped.stderr)
        starts = len((self.root / 'starts').read_text().splitlines())
        result = self.run_control('lan-tailscale')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual('tailscale\n', override.read_text())
        self.assertEqual(commented, (self.state / 'config/module.conf').read_text())
        self.assertEqual('tailscale', self.status()['lanMode'])
        self.assertEqual(starts, len((self.root / 'starts').read_text().splitlines()))
        self.assertFalse((self.state / 'run/tailscaled.pid').exists())
        # Disabled save persists without enabling or starting anything.
        (self.mod / 'disable').touch()
        result = self.run_command('lan-auto')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertTrue((self.mod / 'disable').exists())
        self.assertEqual('auto\n', override.read_text())
        self.assertEqual(starts, len((self.root / 'starts').read_text().splitlines()))
        self.assertEqual('disabled', self.status()['lifecycle'])
        self.assertEqual('auto', self.status()['lanMode'])
        (self.mod / 'disable').unlink()

    def test_native_lan_environment_is_exported_or_cleared_by_mode(self):
        self.start()
        environment = self.daemon_environment()
        self.assertEqual('tailscale0', environment.get('KST_LOCAL_LAN_TUN'))
        self.assertEqual('auto', environment.get('KST_LAN_MODE'))
        self.assertEqual(0, self.run_command('stop').returncode)
        result = self.run_command('lan-tailscale')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        stale = dict(self.env, KST_LOCAL_LAN_TUN='stale0', KST_LAN_MODE='local')
        started = self.run_command('start', env=stale)
        self.assertEqual(0, started.returncode, started.stdout + started.stderr)
        environment = self.daemon_environment()
        self.assertNotIn('KST_LOCAL_LAN_TUN', environment)
        self.assertNotIn('KST_LAN_MODE', environment)
        self.assertEqual('tailscale', self.status()['lanMode'])
        self.assertEqual(0, self.run_command('stop').returncode)
        userspace = self.config.replace('MODE=native', 'MODE=userspace').replace('LAN_MODE=auto', 'LAN_MODE=local')
        self.set_config(userspace)
        self.assertNotIn('lanMode', self.status())
        daemon = self.scripts / 'tailscale-daemon'
        started = subprocess.run(['/bin/sh', str(daemon), 'start'], env=stale,
                                 capture_output=True, text=True, timeout=10)
        self.assertEqual(0, started.returncode, started.stdout + started.stderr)
        environment = self.daemon_environment()
        self.assertNotIn('KST_LOCAL_LAN_TUN', environment)
        self.assertNotIn('KST_LAN_MODE', environment)
        stopped = subprocess.run(['/bin/sh', str(daemon), 'stop'], env=self.env,
                                 capture_output=True, text=True, timeout=10)
        self.assertEqual(0, stopped.returncode, stopped.stdout + stopped.stderr)

    def test_lan_mode_rejects_userspace_invalid_symlinks_and_migration(self):
        override = self.state / 'config/lan-mode'
        self.set_config(self.config.replace('MODE=native', 'MODE=userspace'))
        for command in ('lan-local', 'lan-tailscale', 'lan-auto'):
            result = self.run_command(command)
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(override.exists())
        self.assertNotIn('lanMode', self.status())
        self.set_config(self.config.replace('LAN_MODE=auto', 'LAN_MODE=bogus'))
        result = self.run_command('lan-local')
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(override.exists())
        self.assertNotIn('lanMode', self.status())
        self.set_config(self.config)
        target = self.root / 'outside-lan-mode'
        target.write_text('original\n')
        override.symlink_to(target)
        try:
            result = self.run_command('lan-local')
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual('original\n', target.read_text())
            self.assertTrue(override.is_symlink())
            self.assertNotIn('lanMode', self.status())
        finally:
            override.unlink()
        override.write_text('bogus\n')
        result = self.run_command('lan-local')
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual('bogus\n', override.read_text())
        override.unlink()
        real = self.root / 'real-module.conf'
        real.write_text(self.config)
        config = self.state / 'config/module.conf'
        config.unlink()
        config.symlink_to(real)
        try:
            result = self.run_command('lan-local')
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual(self.config, real.read_text())
            self.assertNotIn('lanMode', self.status())
        finally:
            config.unlink()
            config.write_text(self.config)
        (self.state / 'migration.pending').mkdir()
        try:
            result = self.run_command('lan-local')
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertFalse(override.exists())
        finally:
            (self.state / 'migration.pending').rmdir()
        config_dir = self.state / 'config'
        real_config = self.root / 'real-config'
        config_dir.rename(real_config)
        real_config.chmod(0o755)
        config_dir.symlink_to(real_config)
        try:
            result = self.run_command('lan-local')
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertFalse((real_config / 'lan-mode').exists())
            self.assertEqual(self.config, (real_config / 'module.conf').read_text())
            self.assertEqual(0o755, real_config.stat().st_mode & 0o777)
        finally:
            config_dir.unlink()
            real_config.rename(config_dir)

    def test_lan_mode_defaults_and_cache_tracks_override_changes(self):
        self.set_config(self.config.replace('LAN_MODE=auto\n', ''))
        self.assertEqual('auto', self.status()['lanMode'])
        result = self.common('''
          load_config || exit 1
          [ "$LAN_MODE" = auto ] || exit 2
          printf 'local\\n' > "$CONFIG_DIR/lan-mode"
          load_config || exit 3
          [ "$LAN_MODE" = local ] || exit 4
          printf 'tailscale\\n' > "$CONFIG_DIR/lan-mode"
          load_config || exit 5
          [ "$LAN_MODE" = tailscale ] || exit 6
          printf 'bogus\\n' > "$CONFIG_DIR/lan-mode"
          load_config && exit 7
          [ "$LAN_MODE" = tailscale ] || exit 8
          rm -f "$CONFIG_DIR/lan-mode"
          load_config || exit 9
          [ "$LAN_MODE" = auto ] || exit 10
        ''')
        self.assertEqual(0, result.returncode, result.stderr)

    def test_lan_mode_restart_failure_restores_previous_setting_and_state(self):
        self.start()
        result = self.run_command('lan-tailscale')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        override = self.state / 'config/lan-mode'
        self.assertEqual('tailscale\n', override.read_text())
        environment = self.daemon_environment()
        self.assertNotIn('KST_LOCAL_LAN_TUN', environment)
        self.assertNotIn('KST_LAN_MODE', environment)
        source = (ROOT / 'tests/runtime/fake_runtime.py').read_text()
        marker = 'args = sys.argv[1:]\n'
        source = source.replace(
            marker,
            marker + "if name == 'tailscaled' and os.environ.get('KST_LAN_MODE') == 'local':\n    sys.exit(1)\n")
        (self.bin / 'tailscaled').write_text(source)
        (self.bin / 'tailscaled').chmod(0o755)
        original = (self.state / 'config/module.conf').read_text()
        starts = len((self.root / 'starts').read_text().splitlines())
        result = self.run_command('lan-local')
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual('tailscale\n', override.read_text())
        self.assertEqual(original, (self.state / 'config/module.conf').read_text())
        status = self.status()
        self.assertEqual('tailscale', status['lanMode'])
        self.assertEqual('running', status['components']['daemon'])
        self.assertEqual('running', status['lifecycle'])
        self.assertGreater(len((self.root / 'starts').read_text().splitlines()), starts)
        environment = self.daemon_environment()
        self.assertNotIn('KST_LOCAL_LAN_TUN', environment)
        self.assertNotIn('KST_LAN_MODE', environment)


if __name__ == '__main__':
    unittest.main()
