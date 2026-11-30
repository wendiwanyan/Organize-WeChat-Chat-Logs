"""Offline checks for original, standalone icon assets; no native app launch."""
from pathlib import Path
import struct
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]


class AppIconTests(unittest.TestCase):
    def test_master_png_is_1024_rgba(self):
        data = (ROOT / 'assets/app-icon.png').read_bytes()
        self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(data[12:16], b'IHDR')
        self.assertEqual(struct.unpack('>II', data[16:24]), (1024, 1024))
        self.assertEqual(data[24:26], bytes([8, 6]))

    def test_icns_container_has_multiple_resolutions(self):
        data = (ROOT / 'assets/AppIcon.icns').read_bytes()
        self.assertEqual(data[:4], b'icns')
        self.assertEqual(struct.unpack('>I', data[4:8])[0], len(data))
        offset, tags = 8, set()
        while offset < len(data):
            self.assertGreaterEqual(len(data) - offset, 8)
            size = struct.unpack('>I', data[offset + 4:offset + 8])[0]
            self.assertGreaterEqual(size, 8)
            self.assertLessEqual(offset + size, len(data))
            tags.add(data[offset:offset + 4])
            offset += size
        self.assertEqual(offset, len(data))
        self.assertIn(b'ic10', tags)  # 1024px / 512pt @2x.
        self.assertGreaterEqual(len(tags), 8)

    def test_svg_has_no_external_resources_or_scripts(self):
        data = (ROOT / 'assets/app-icon.svg').read_text(encoding='utf-8')
        self.assertNotIn('<!DOCTYPE', data)
        self.assertNotIn('<!ENTITY', data)
        root = ET.fromstring(data)
        self.assertEqual(root.attrib['viewBox'], '0 0 1024 1024')
        for element in root.iter():
            self.assertNotIn(element.tag.split('}')[-1],
                             {'script', 'foreignObject', 'image', 'iframe'})
            for key, value in element.attrib.items():
                self.assertFalse(key.lower().startswith('on'))
                if key.split('}')[-1] == 'href':
                    self.assertTrue(value.startswith('#'))
                if 'url(' in value:
                    self.assertTrue(value.startswith('url(#'))


if __name__ == '__main__':
    unittest.main()
