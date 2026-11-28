import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import binary_dependencies as dependencies
from tests import test_release_builder


class BinaryDependencyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "source"
        self.cache = Path(temporary.name) / "cache"
        test_release_builder.ReleaseBuilderTests().make_source(self.source)
        self.downloads = test_release_builder.prepare_dependencies(self.source, cache=False)

    def download(self, url, **kwargs):
        return io.BytesIO(self.downloads[url])

    def fetch(self, offline=False):
        return dependencies.binary_payloads(self.source, self.cache, offline)

    def replace_arm_archive(self, members):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for member, data in members:
                archive.addfile(member, io.BytesIO(data))
        manifest = self.source / "files/binaries.json"
        pins = json.loads(manifest.read_text())
        arm = pins["tailscale"]["archives"]["arm"]
        self.downloads[arm["url"]] = buffer.getvalue()
        arm["sha256"] = hashlib.sha256(buffer.getvalue()).hexdigest()
        manifest.write_text(json.dumps(pins))

    def test_downloads_pinned_artifacts_and_reuses_verified_cache_offline(self):
        with patch.object(dependencies, "urlopen", side_effect=self.download) as download:
            payloads = self.fetch()
        self.assertEqual(4, download.call_count)
        for name, data in payloads.items():
            self.assertEqual((self.source / name).read_bytes(), data)
        self.assertEqual(4, len(list(self.cache.iterdir())))
        with patch.object(dependencies, "urlopen", side_effect=AssertionError("unexpected network access")):
            self.assertEqual(payloads, self.fetch(offline=True))

    def test_missing_offline_cache_fails_without_network_access(self):
        with patch.object(dependencies, "urlopen") as download:
            with self.assertRaisesRegex(FileNotFoundError, "missing cached dependency"):
                self.fetch(offline=True)
        download.assert_not_called()

    def test_corrupt_cache_is_rejected_on_every_build(self):
        with patch.object(dependencies, "urlopen", side_effect=self.download):
            self.fetch()
        for entry in self.cache.iterdir():
            entry.write_bytes(b"corrupt")
        with patch.object(dependencies, "urlopen") as download:
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch: cached dependency"):
                self.fetch(offline=True)
        download.assert_not_called()

    def test_bad_download_is_not_cached(self):
        with patch.object(dependencies, "urlopen", return_value=io.BytesIO(b"tampered")):
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                self.fetch()
        self.assertEqual([], list(self.cache.iterdir()))

    def test_interrupted_download_is_not_cached(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [b"partial", OSError("interrupted")]
        with patch.object(dependencies, "urlopen", return_value=response):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.fetch()
        self.assertEqual([], list(self.cache.iterdir()))

    def test_download_size_limit_is_enforced(self):
        with patch.object(dependencies, "urlopen", side_effect=self.download), \
                patch.object(dependencies, "MAX_DOWNLOAD_SIZE", 1):
            with self.assertRaisesRegex(ValueError, "download is too large"):
                self.fetch()
        self.assertEqual([], list(self.cache.iterdir()))

    def test_version_mismatch_is_rejected_before_downloading(self):
        (self.source / "files/VERSION.txt").write_text("v9.9.9\n")
        with patch.object(dependencies, "urlopen") as download:
            with self.assertRaisesRegex(ValueError, "does not match files/VERSION.txt"):
                self.fetch()
        download.assert_not_called()

    def test_archives_must_contain_each_expected_regular_file_once(self):
        name = "tailscale_1.2.3_arm/tailscale"
        regular = tarfile.TarInfo(name)
        regular.size = len(b"arm-cli")
        link = tarfile.TarInfo(name)
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        for members in ([], [(link, b"")], [(regular, b"arm-cli"), (regular, b"arm-cli")]):
            with self.subTest(members=members):
                self.replace_arm_archive(members)
                with patch.object(dependencies, "urlopen", side_effect=self.download):
                    with self.assertRaisesRegex(ValueError, "expected one regular archive member"):
                        self.fetch()

    def test_non_https_download_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must use HTTPS"):
            dependencies.cached_download({"url": "http://example.invalid/binary", "sha256": "0" * 64}, self.cache, False)


if __name__ == "__main__":
    unittest.main()
