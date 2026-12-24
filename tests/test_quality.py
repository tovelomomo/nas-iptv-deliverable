import unittest
from iptv.quality import quality_key
import test_media_probe
from iptv.quality import media_quality


class QualityTests(unittest.TestCase):
    def test_real_media_dimensions(self):
        info = media_quality(test_media_probe.MediaProbeTests().clip())
        self.assertEqual((info['width'], info['height']), (64, 64))
        self.assertEqual(info['fps'], 10)

    def test_stability_then_definition_and_motion(self):
        base = {'latency': 1, 'mbps': 30, 'required_mbps': 4, 'height': 720, 'fps': 25}
        hd = base | {'height': 1080}
        self.assertLess(quality_key(hd), quality_key(base))
        self.assertLess(quality_key(base), quality_key(hd | {'mbps': 2}))
        self.assertLess(quality_key(hd | {'fps': 50}, sports=True), quality_key(base | {'height': 2160}, sports=True))
        self.assertLess(quality_key(hd | {'codec': 'h264'}), quality_key(base | {'height': 2160, 'codec': 'hevc'}))
