import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import binary_dependencies as dependencies  # noqa: E402


BUILDER = ROOT / "scripts" / "build_release.py"
WRAPPER = ROOT / "scripts" / "build-release.sh"
VERIFIER = ROOT / "scripts" / "verify-package.py"
PAYLOAD_FILES = (
    "files/VERSION.txt",
    "files/tailscale-arm",
    "files/tailscale-arm64",
    "files/tailscaled-arm",
    "files/tailscaled-arm64",
    "files/hev-socks5-tunnel-linux-arm",
    "files/hev-socks5-tunnel-linux-arm64",
)
ENGINE_FILES = (
    "files/tailscale-arm",
    "files/tailscaled-arm",
    "files/tailscale-arm64",
    "files/tailscaled-arm64",
    "files/VERSION.txt",
)


def write_manifest(root: Path) -> None:
    lines = []
    for name in sorted(PAYLOAD_FILES):
        data = (root / name).read_bytes()
        if name == "files/VERSION.txt":
            data = data.replace(b"\r\n", b"\n")
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (root / "files/manifest.sha256").write_bytes("".join(lines).encode("ascii"))


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, url: str):
        super().__init__(data)
        self.url = url

    def geturl(self) -> str:
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def zip_bytes(members: list[tuple[str, bytes, int]]) -> bytes:
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data, mode in members:
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                archive.writestr(info, data)
    return buffer.getvalue()


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    }


class ReleaseBuilderTests(unittest.TestCase):
    def make_source(self, root: Path) -> None:
        files = {
            "module.prop": b"id=kernelsu-tailscaled\nname=KernelSU-Tailscaled\nversion=1.2.3.4\nversionCode=01020304\nauthor=test\ndescription=test\n",
            "module.json": b'{"metamodule":false,"sourceUrl":"https://github.com/WayneShao/KernelSU-Tailscaled"}\n',
            "update-kernelsu.json": b"{}\n",
            "control.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/bundle-lib.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/runtime-control.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/install-runtime.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/activate-runtime.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/migrate-legacy.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/status-summary.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/hot-finalize.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/build-compat-engine.sh": b"#!/usr/bin/env bash\nexit 1\n",
            "customize.sh": b"#!/system/bin/sh\nexit 0\n",
            "service.sh": b"#!/system/bin/sh\nexit 0\n",
            "action.sh": b"#!/system/bin/sh\nexit 0\n",
            "uninstall.sh": b"#!/system/bin/sh\nexit 0\n",
            "skip_mount": b"\n",
            "LICENSE": b"test license\n",
            "NOTICE": b"test notice\n",
            "META-INF/com/google/android/update-binary": b"#!/sbin/sh\nexit 0\n",
            "META-INF/com/google/android/updater-script": b"#MAGISK\n",
            "webroot/index.html": b"<!doctype html><title>Tailscale</title>\n",
            "webroot/licenses/Apache-2.0.txt": b"Apache License 2.0 fixture\n",
            "webroot/licenses/Lucide.txt": b"Lucide license fixture\n",
            "tailscale/config/module.conf": b"MODE=native\n",
            "tailscale/scripts/tailscale-service": b"#!/system/bin/sh\nexit 0\n",
            "files/VERSION.txt": b"v1.2.3\n",
            "files/tailscale-arm": b"arm-cli",
            "files/tailscaled-arm": b"arm-daemon",
            "files/hev-socks5-tunnel-linux-arm": b"arm-tunnel",
            "files/tailscale-arm64": b"arm64-cli",
            "files/tailscaled-arm64": b"arm64-daemon",
            "files/hev-socks5-tunnel-linux-arm64": b"arm64-tunnel",
            "engine/compat/source.json": json.dumps({
                "upstreamVersion": "1.106.5",
                "sourceUrl": "https://example.invalid/tailscale-v1.106.5.tar.gz",
                "sourceSha256": "0" * 64,
                "goVersion": "go1.27.5",
            }).encode(),
        }
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        write_manifest(root)

    def build(self, source: Path, output: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        arguments = extra or ("--use-existing-binaries",)
        return subprocess.run(
            [
                sys.executable,
                str(BUILDER),
                "--source",
                str(source),
                "--output",
                str(output),
                *arguments,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )

    def test_compatibility_policy_is_normalized_from_windows_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'source'
            self.make_source(source)
            (source / 'tailscale/engine-policy').write_bytes(b'bundled-compatibility\r\n')
            result = self.build(source, root / 'out')
            self.assertEqual(result.returncode, 0, result.stderr)
            for package in (root / 'out').glob('*.zip'):
                with zipfile.ZipFile(package) as archive:
                    self.assertEqual(archive.read('tailscale/engine-policy'), b'bundled-compatibility\n')

    def test_builds_verified_reproducible_architecture_packages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            source = temp / "source"
            first = temp / "first"
            second = temp / "second"
            self.make_source(source)
            before = snapshot(source)

            first_result = self.build(source, first)
            second_result = self.build(source, second, "--offline")

            self.assertEqual(0, first_result.returncode, first_result.stderr)
            self.assertEqual(0, second_result.returncode, second_result.stderr)
            expected = {
                "KernelSU-Tailscaled-v1.2.3.4.zip": "all",
                "KernelSU-Tailscaled-arm-v1.2.3.4.zip": "arm",
                "KernelSU-Tailscaled-arm64-v1.2.3.4.zip": "arm64",
            }
            self.assertEqual(expected.keys(), {path.name for path in first.glob("*.zip")})
            for name, arch in expected.items():
                first_zip = first / name
                second_zip = second / name
                self.assertEqual(
                    hashlib.sha256(first_zip.read_bytes()).digest(),
                    hashlib.sha256(second_zip.read_bytes()).digest(),
                )
                verified = subprocess.run(
                    [sys.executable, str(VERIFIER), "--zip", str(first_zip), "--arch", arch],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(0, verified.returncode, verified.stderr)
                with zipfile.ZipFile(first_zip) as archive:
                    names = set(archive.namelist())
                    self.assertIn("META-INF/com/google/android/update-binary", names)
                    architectures = ('arm', 'arm64') if arch == 'all' else (arch,)
                    for selected in architectures:
                        manifest = dict(line.split('  ', 1)[::-1] for line in archive.read(f'files/bundle-{selected}.sha256').decode().splitlines())
                        self.assertEqual(hashlib.sha256(archive.read(f'files/tailscale-{selected}')).hexdigest(), manifest['bin/tailscale'])
                        self.assertIn('control.sh', manifest)
                        self.assertIn('scripts/activate-runtime.sh', manifest)
                        self.assertNotIn('bundle.sha256', manifest)
                        self.assertEqual(hashlib.sha256(archive.read('module.prop')).hexdigest(), manifest['module.prop'])
                    update_binary_mode = (
                        archive.getinfo("META-INF/com/google/android/update-binary").external_attr >> 16
                    ) & 0o777
                    self.assertEqual(0o755, update_binary_mode)
                    if arch != "all":
                        other = "arm64" if arch == "arm" else "arm"
                        self.assertNotIn(f"files/tailscale-{other}", names)
            self.assertEqual(before, snapshot(source))

    def test_bad_pins_or_missing_payloads_fail_before_writing_packages(self) -> None:
        cases = (
            ("missing-manifest", lambda s: (s / "files/manifest.sha256").unlink(), "missing binary manifest"),
            ("missing-helper", lambda s: (s / "files/hev-socks5-tunnel-linux-arm").unlink(), "missing release payload: files/hev-socks5-tunnel-linux-arm"),
            ("tampered", lambda s: (s / "files/tailscale-arm").write_bytes(b"tampered"), "SHA-256 mismatch: files/tailscale-arm"),
            ("missing-entry", lambda s: (s / "files/manifest.sha256").write_text("\n".join((s / "files/manifest.sha256").read_text().splitlines()[1:]) + "\n"), "must cover exactly the pinned payloads"),
            ("extra-entry", lambda s: (s / "files/manifest.sha256").write_text((s / "files/manifest.sha256").read_text() + "0" * 64 + "  files/tailscale-extra\n"), "must cover exactly the pinned payloads"),
            ("bad-line", lambda s: (s / "files/manifest.sha256").write_text("not a pin\n"), "invalid binary manifest line"),
        )
        for label, mutate, message in cases:
            with self.subTest(label):
                with tempfile.TemporaryDirectory() as temp_dir:
                    source = Path(temp_dir) / "source"
                    output = Path(temp_dir) / "out"
                    self.make_source(source)
                    mutate(source)
                    result = self.build(source, output)
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn(message, result.stderr)
                    self.assertFalse(output.exists())

    @unittest.skipUnless(shutil.which("sh"), "POSIX sh is not available")
    def test_build_release_wrapper_offline_skips_preparation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            output = root / "out"
            self.make_source(source)
            for name in ("files/tailscale-arm", "files/hev-socks5-tunnel-linux-arm"):
                (source / name).unlink()
            result = subprocess.run(
                ["sh", str(WRAPPER), "--source", str(source), "--output", str(output), "--use-existing-binaries"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertIn("missing release payload", result.stderr)
            self.assertFalse((source / "files/tailscale-arm").exists())
            for name in ("files/tailscale-arm", "files/hev-socks5-tunnel-linux-arm"):
                (source / name).write_bytes(b"arm-cli" if "tailscale" in name else b"arm-tunnel")
            result = subprocess.run(
                ["sh", str(WRAPPER), "--source", str(source), "--output", str(output), "--offline"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(3, len(list(output.glob("*.zip"))))


class BinaryDependencyTests(unittest.TestCase):
    URL = "https://example.invalid/KernelSU-Tailscaled-v2.0.6.zip"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        ReleaseBuilderTests().make_source(self.source)

    def archive_with(self, members):
        data = zip_bytes(members)
        digest = hashlib.sha256(data).hexdigest()
        context = (
            patch.object(dependencies, "HEV_ARCHIVE_URL", self.URL),
            patch.object(dependencies, "HEV_ARCHIVE_SHA256", digest),
            patch.object(dependencies, "HEV_ARCHIVE_SIZE", len(data)),
        )
        self.addCleanup(context[0].stop)
        self.addCleanup(context[1].stop)
        self.addCleanup(context[2].stop)
        context[0].start()
        context[1].start()
        context[2].start()
        return data

    def fake_download(self, files):
        def download(url, timeout=60):
            if url not in files:
                raise AssertionError(f"unexpected URL: {url}")
            return FakeResponse(files[url], url)
        return download

    def valid_hev_members(self):
        return [
            ("files/hev-socks5-tunnel-linux-arm", b"new-arm-tunnel", 0o100755),
            ("files/hev-socks5-tunnel-linux-arm64", b"new-arm64-tunnel", 0o100755),
            ("../escape", b"bad", 0o100755),
            ("scripts/evil.sh", b"bad", 0o100755),
        ]

    def test_existing_payloads_need_no_network_or_build(self) -> None:
        before = snapshot(self.source)
        with patch.object(dependencies, "urlopen", side_effect=AssertionError("network")), \
                patch.object(dependencies.subprocess, "run", side_effect=AssertionError("build")):
            dependencies.prepare_payloads(self.source)
            dependencies.prepare_payloads(self.source, offline=True)
        self.assertEqual(before, snapshot(self.source))

    def test_offline_cli_does_not_fill_missing_payloads(self) -> None:
        (self.source / "files/tailscale-arm").unlink()
        (self.source / "files/hev-socks5-tunnel-linux-arm").unlink()
        with patch.object(dependencies, "urlopen", side_effect=AssertionError("network")), \
                patch.object(dependencies.subprocess, "run", side_effect=AssertionError("build")), \
                patch.object(sys, "argv", ["binary_dependencies.py", "--source", str(self.source), "--use-existing-binaries"]):
            self.assertEqual(0, dependencies.main())
        self.assertFalse((self.source / "files/tailscale-arm").exists())
        self.assertFalse((self.source / "files/hev-socks5-tunnel-linux-arm").exists())

    def test_fetches_only_missing_hev_members_without_unsafe_extraction(self) -> None:
        data = self.archive_with(self.valid_hev_members())
        arm = self.source / "files/hev-socks5-tunnel-linux-arm"
        arm.unlink()
        before = snapshot(self.source)
        with patch.object(dependencies, "urlopen", side_effect=self.fake_download({self.URL: data})) as download, \
                patch.object(dependencies.subprocess, "run", side_effect=AssertionError("build")):
            dependencies.prepare_payloads(self.source)
        self.assertEqual(1, download.call_count)
        self.assertEqual(b"new-arm-tunnel", arm.read_bytes())
        self.assertEqual(b"arm64-tunnel", (self.source / "files/hev-socks5-tunnel-linux-arm64").read_bytes())
        after = snapshot(self.source)
        self.assertEqual(set(after), set(before) | {"files/hev-socks5-tunnel-linux-arm"})
        self.assertFalse((self.source / "scripts/evil.sh").exists())
        self.assertFalse((self.root / "escape").exists())
        self.assertEqual(list(self.root.glob("*.zip")), [])
        with patch.object(dependencies, "urlopen", side_effect=AssertionError("network")):
            dependencies.prepare_payloads(self.source)

    def test_bad_hev_archive_or_pins_fail_closed(self) -> None:
        arm = self.source / "files/hev-socks5-tunnel-linux-arm"
        arm.unlink()
        valid = zip_bytes(self.valid_hev_members())
        cases = (
            ("checksum", lambda: patch.object(dependencies, "HEV_ARCHIVE_SHA256", "0" * 64), valid, "SHA-256 mismatch", {}),
            ("size", lambda: patch.object(dependencies, "HEV_ARCHIVE_SIZE", len(valid) + 1), valid, "size mismatch", {}),
            ("bounded", lambda: patch.object(dependencies, "MAX_ARCHIVE_SIZE", 4), valid, "download is too large", {}),
            ("http", lambda: patch.object(dependencies, "HEV_ARCHIVE_URL", "http://example.invalid/a.zip"), valid, "must use HTTPS", {}),
            ("not-zip", lambda: patch.object(dependencies, "HEV_ARCHIVE_SIZE", 5), b"hello", "invalid pinned archive", {}),
        )
        for label, mutate, data, message, _ in cases:
            with self.subTest(label):
                with patch.object(dependencies, "HEV_ARCHIVE_URL", self.URL), \
                        patch.object(dependencies, "HEV_ARCHIVE_SHA256", hashlib.sha256(data).hexdigest()), \
                        patch.object(dependencies, "HEV_ARCHIVE_SIZE", len(data)), \
                        patch.object(dependencies, "urlopen", side_effect=self.fake_download({self.URL: data})):
                    with mutate():
                        with self.assertRaisesRegex(ValueError, message):
                            dependencies.prepare_payloads(self.source)
                self.assertFalse(arm.exists())

    def test_archive_members_must_be_unique_regular_files(self) -> None:
        arm = self.source / "files/hev-socks5-tunnel-linux-arm"
        regular = [("files/hev-socks5-tunnel-linux-arm", b"x", 0o100755),
                   ("files/hev-socks5-tunnel-linux-arm64", b"y", 0o100755)]
        cases = (
            ("missing", regular[1:]),
            ("duplicate", regular + [regular[0]]),
            ("symlink", [("files/hev-socks5-tunnel-linux-arm", b"x", 0o120777), regular[1]]),
            ("directory", [("files/hev-socks5-tunnel-linux-arm", b"", 0o040755), regular[1]]),
        )
        for label, members in cases:
            with self.subTest(label):
                if arm.exists():
                    arm.unlink()
                data = self.archive_with(members)
                with patch.object(dependencies, "urlopen", side_effect=self.fake_download({self.URL: data})):
                    with self.assertRaisesRegex(ValueError, "expected one regular archive member"):
                        dependencies.prepare_payloads(self.source)
                self.assertFalse(arm.exists())

    def configure_engine_source(self, data: bytes) -> tuple[str, Path]:
        url = "https://example.invalid/tailscale-v1.106.5.tar.gz"
        path = self.source / "engine/compat/source.json"
        pins = json.loads(path.read_text())
        pins["sourceUrl"] = url
        pins["sourceSha256"] = hashlib.sha256(data).hexdigest()
        path.write_text(json.dumps(pins))
        return url, path

    def test_builds_only_missing_engine_payloads_in_external_temp(self) -> None:
        tarball = b"pinned-upstream-source"
        url, _ = self.configure_engine_source(tarball)
        for name in ("files/tailscale-arm", "files/tailscaled-arm"):
            (self.source / name).unlink()
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            script, archive, output = command[1:]
            self.assertEqual(Path(script), self.source / "scripts/build-compat-engine.sh")
            self.assertEqual(Path(archive).read_bytes(), tarball)
            output_path = Path(output)
            self.assertFalse(output_path.resolve().is_relative_to(self.source.resolve()))
            self.assertNotIn(".", Path(output).parts)
            output_path.mkdir(parents=True)
            for filename, content in {
                "tailscale-arm": b"built-arm-cli",
                "tailscaled-arm": b"built-arm-daemon",
                "tailscale-arm64": b"must-not-overwrite",
                "tailscaled-arm64": b"built-arm64-daemon",
                "VERSION.txt": b"v9.9.9\n",
                "Tailscale-LICENSE.txt": b"license",
            }.items():
                (output_path / filename).write_bytes(content)
            return subprocess.CompletedProcess(command, 0, "built", "")

        before = snapshot(self.source)
        with patch.dict(os.environ, {"GO": "/opt/fake-go"}), \
                patch.object(dependencies, "urlopen", side_effect=self.fake_download({url: tarball})) as download, \
                patch.object(dependencies.subprocess, "run", side_effect=fake_run):
            dependencies.prepare_payloads(self.source)

        self.assertEqual(1, download.call_count)
        self.assertEqual(1, len(calls))
        command, kwargs = calls[0]
        self.assertEqual(command[0], "bash")
        self.assertEqual(kwargs["env"]["GO"], "/opt/fake-go")
        self.assertEqual(Path(kwargs["cwd"]).resolve(), self.source.resolve())
        self.assertFalse(Path(command[2]).exists(), "external temp directory must be cleaned up")
        self.assertEqual((self.source / "files/tailscale-arm").read_bytes(), b"built-arm-cli")
        self.assertEqual((self.source / "files/tailscaled-arm").read_bytes(), b"built-arm-daemon")
        self.assertEqual((self.source / "files/tailscale-arm64").read_bytes(), b"arm64-cli")
        self.assertEqual((self.source / "files/tailscaled-arm64").read_bytes(), b"arm64-daemon")
        self.assertEqual((self.source / "files/VERSION.txt").read_bytes(), b"v1.2.3\n")
        self.assertFalse((self.source / "files/Tailscale-LICENSE.txt").exists())
        after = snapshot(self.source)
        self.assertEqual(set(after), set(before) | {"files/tailscale-arm", "files/tailscaled-arm"})
        with patch.object(dependencies, "urlopen", side_effect=AssertionError("network")), \
                patch.object(dependencies.subprocess, "run", side_effect=AssertionError("build")):
            dependencies.prepare_payloads(self.source)

    def test_engine_build_failures_and_bad_source_pins_fail_closed(self) -> None:
        tarball = b"pinned-upstream-source"
        url, pins_path = self.configure_engine_source(tarball)
        arm = self.source / "files/tailscale-arm"
        arm.unlink()
        (self.source / "files/tailscaled-arm").unlink()

        def failing_run(command, **kwargs):
            return subprocess.CompletedProcess(command, 2, "", "Go 1.27.5 required")

        with patch.object(dependencies, "urlopen", side_effect=self.fake_download({url: tarball})), \
                patch.object(dependencies.subprocess, "run", side_effect=failing_run):
            with self.assertRaisesRegex(RuntimeError, "engine source build failed.*Go 1.27.5 required"):
                dependencies.prepare_payloads(self.source)
        self.assertFalse(arm.exists())

        partial_outputs = {"tailscale-arm": b"built-arm-cli"}
        def partial_run(command, **kwargs):
            output = Path(command[3])
            output.mkdir(parents=True)
            for filename, content in partial_outputs.items():
                (output / filename).write_bytes(content)
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(dependencies, "urlopen", side_effect=self.fake_download({url: tarball})), \
                patch.object(dependencies.subprocess, "run", side_effect=partial_run):
            with self.assertRaisesRegex(FileNotFoundError, "did not produce tailscaled-arm"):
                dependencies.prepare_payloads(self.source)
        self.assertFalse(arm.exists())

        wrong_tarball = b"tampered-upstream-source"
        with patch.object(dependencies, "urlopen", side_effect=self.fake_download({url: wrong_tarball})), \
                patch.object(dependencies.subprocess, "run", side_effect=AssertionError("build")):
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                dependencies.prepare_payloads(self.source)
        self.assertFalse(arm.exists())

        original = json.loads(pins_path.read_text())
        bad_pins = (
            ("http-url", {"sourceUrl": "http://example.invalid/source.tar.gz"}, "must use HTTPS"),
            ("bad-hash", {"sourceSha256": "not-a-hash"}, "invalid engine source SHA-256 pin"),
            ("bad-go", {"goVersion": "go1.27.5; rm -rf"}, "invalid engine Go version pin"),
            ("missing-key", {"sourceUrl": None}, "missing engine source pin"),
        )
        for label, changes, message in bad_pins:
            with self.subTest(label):
                pins = dict(original, **changes)
                if "sourceUrl" in changes and changes["sourceUrl"] is None:
                    del pins["sourceUrl"]
                pins_path.write_text(json.dumps(pins))
                with patch.object(dependencies, "urlopen", side_effect=AssertionError("network")), \
                        patch.object(dependencies.subprocess, "run", side_effect=AssertionError("build")):
                    with self.assertRaisesRegex(ValueError, message):
                        dependencies.prepare_payloads(self.source)
        self.assertFalse(arm.exists())


if __name__ == "__main__":
    unittest.main()
