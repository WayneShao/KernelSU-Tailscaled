import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class MetadataTests(unittest.TestCase):
    def test_bundled_tailscale_has_standalone_android_support(self):
        self.assertEqual(
            'v1.106.5',
            (ROOT / 'files/VERSION.txt').read_text(encoding='ascii').strip(),
        )
        source = json.loads((ROOT / 'engine/compat/source.json').read_text())
        self.assertEqual('1.106.5', source['upstreamVersion'])
        self.assertEqual('1.106.5-kst1', source['buildVersion'])
        self.assertIn(source['buildVersion'], (ROOT / 'NOTICE').read_text())

    def test_current_release_identity(self):
        props = dict(line.split('=', 1) for line in (ROOT / 'module.prop').read_text().splitlines() if '=' in line)
        self.assertEqual('kernelsu-tailscaled', props['id'])
        self.assertEqual('KernelSU-Tailscaled', props['name'])
        self.assertEqual('2.0.6', props['version'])
        self.assertEqual(20000019, int(props['versionCode']))
        self.assertEqual('WayneShao; based on ryukora and ANASFANANI', props['author'])
        self.assertIn('/KernelSU-Tailscaled/', props['updateJson'])
        self.assertNotEqual('update.json', props['updateJson'].rsplit('/', 1)[-1])

    def test_store_metadata_preserves_provenance(self):
        self.assertTrue((ROOT / 'module.json').is_file(), 'Store metadata is missing')
        meta = json.loads((ROOT / 'module.json').read_text())
        self.assertFalse(meta['metamodule'])
        self.assertEqual('https://github.com/WayneShao/KernelSU-Tailscaled', meta['sourceUrl'])
        self.assertTrue(meta['summary'])
        authors = {author['name'] for author in meta['additionalAuthors']}
        self.assertIn('ryukora', authors)
        self.assertIn('ANASFANANI', authors)

    def test_retired_feed_is_absent_and_stable_feed_matches_release(self):
        self.assertFalse((ROOT / 'update.json').exists())
        meta = json.loads((ROOT / 'update-kernelsu.json').read_text())
        props = dict(line.split('=', 1) for line in (ROOT / 'module.prop').read_text().splitlines() if '=' in line)
        version = 'v' + props['version']
        self.assertEqual(version, meta['version'])
        self.assertEqual(int(props['versionCode']), meta['versionCode'])
        self.assertEqual('https://github.com/WayneShao/KernelSU-Tailscaled/releases/download/'
                         f'{version}/KernelSU-Tailscaled-{version}.zip', meta['zipUrl'])
