import unittest
from unittest.mock import patch
from iptv.core import probe
from iptv.review import guarded_publish


class ImprovementTests(unittest.TestCase):
    def test_preview_quality_limits_and_independent_backups(self):
        from iptv.sports import quality_reason
        from iptv.lineup import choose_lineup
        from iptv.store import DEFAULTS
        self.assertIn('低于', quality_reason({'height': 360}, DEFAULTS))
        self.assertIn('低帧率', quality_reason({'height': 720, 'fps': 5}, DEFAULTS))
        self.assertIn('低码率', quality_reason({'height': 720, 'fps': 25, 'required_mbps': .1}, DEFAULTS))
        self.assertEqual(quality_reason({'height': 720, 'fps': 50, 'required_mbps': 2}, DEFAULTS), '')
        base = {'height': 1080, 'fps': 25, 'latency': 1, 'mbps': 20, 'required_mbps': 3}
        row = {'key': 'CCTV-1', 'name': 'CCTV-1', 'group': '央视', 'lines': [
            base | {'url': 'https://a.test/1'}, base | {'url': 'https://a.test/2'},
            base | {'url': 'https://b.test/1', 'height': 720}]}
        result = choose_lineup([row], DEFAULTS | {'line_limit': 2}, {'selected': ['CCTV-1']})
        self.assertEqual([line['url'] for line in result[0]['lines']], ['https://a.test/1', 'https://b.test/1'])
    def test_publication_review_fallback_drops_over_twenty_seconds(self):
        from iptv.web import plugin_review_ok, plugin_selected
        stages={name:'通过' for name in ('播放','搜索','分类')}
        self.assertFalse(plugin_review_ok({'elapsed':26,'阶段检查':stages}))
        self.assertTrue(plugin_review_ok({'elapsed':12,'阶段检查':stages}))
        row={'id':'abc','elapsed':12,'阶段检查':stages,'site':{'key':'nas-plugin-abc'}}
        self.assertFalse(plugin_selected(row,{'accepted':['other']}))
        self.assertTrue(plugin_selected(row,{'accepted':['abc']}))

    def test_manually_blocked_plugin_is_excluded_from_publication(self):
        from iptv.web import manually_blocked_plugin
        row = {'id': 'abc', 'name': '独播 • 影视', 'aliases': ['独播 • 影视'],
               'site': {'key': 'nas-plugin-abc'}}
        auto_only = {'entries': [{'ids': ['abc', 'nas-plugin-abc']}]}
        self.assertFalse(manually_blocked_plugin(row, auto_only))
        manual = {'manual_names': ['独播 • 影视'], 'entries': []}
        self.assertTrue(manually_blocked_plugin(row, manual))

    def test_external_audio_master_keeps_audio_but_excludes_preview(self):
        from iptv.core import filter_hls_quality
        body = b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",URI="sound.m3u8"\n#EXT-X-STREAM-INF:RESOLUTION=640x360,AUDIO="audio"\npreview.m3u8\n#EXT-X-STREAM-INF:RESOLUTION=1280x720,AUDIO="audio"\nhd.m3u8\n'
        result = filter_hls_quality(body, 720)
        self.assertIn(b'sound.m3u8', result)
        self.assertIn(b'hd.m3u8', result)
        self.assertNotIn(b'preview.m3u8', result)
        with self.assertRaises(ValueError): filter_hls_quality(body, 1080)
        slow = body.replace(b'RESOLUTION=1280x720', b'RESOLUTION=1280x720,FRAME-RATE=5,BANDWIDTH=100000')
        with self.assertRaises(ValueError): filter_hls_quality(slow, 720, 20, 300)

    def test_refreshed_session_cannot_select_only_preview_variant(self):
        from iptv.core import select_play_variant
        body = b'#EXTM3U\n#EXT-X-STREAM-INF:RESOLUTION=640x360\npreview.m3u8\n'
        with patch('iptv.core.fetch', return_value=('https://video.test/master.m3u8', body)):
            with self.assertRaises(ValueError):
                select_play_variant('https://video.test/master.m3u8', 720, min_height=720)

    def test_refreshed_session_without_declared_resolution_keeps_best_bandwidth(self):
        from iptv.core import select_play_variant
        body = b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000\nlow.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=9000000\nhigh.m3u8\n'
        with patch('iptv.core.fetch', return_value=('https://video.test/master.m3u8', body)):
            self.assertIn('high.m3u8', select_play_variant('https://video.test/master.m3u8', 720, min_height=720))

    def test_master_measures_multiple_levels_and_falls_back(self):
        master = b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=1920x1080\nhd.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\nsd.m3u8\n'
        def single(url, fp, decode, headers, metrics, observer, allow_private=False):
            if 'hd.' in url:
                metrics.update(height=1080, width=1920, fps=50, mbps=1, required_mbps=9)
            else:
                metrics.update(height=720, width=1280, fps=50, mbps=20, required_mbps=2)
            return 1, []
        m = {}
        with patch('iptv.core.fetch', return_value=('https://video.test/live.m3u8', master)), patch('iptv.core._probe_single', side_effect=single) as calls:
            probe('https://video.test/live.m3u8', metrics=m, sports=True, min_height=720)
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(m['height'], 720)
        self.assertEqual(m['variant_url'], 'https://video.test/sd.m3u8')

    def test_abrupt_drop_is_staged_instead_of_replacing_current(self):
        old = {'live': [1] * 100, 'vod': [1] * 10, 'vod_home': {'kept': True}}
        candidate = {'live': [1] * 10, 'vod': [], 'vod_home': {}}
        report = {}
        with patch('iptv.store.settings', return_value={'channel_limit': 250}), patch('iptv.review.publish') as publish:
            guarded_publish(old, candidate, report)
        calls = {call.args[0]: call.args[1] for call in publish.call_args_list}
        self.assertEqual(calls['catalog.json']['live'], old['live'])
        self.assertEqual(calls['catalog.json']['vod_home'], old['vod_home'])
        self.assertEqual(calls['catalog-review.json']['candidate'], candidate)
        self.assertIn('发布保护', report)

    def test_low_resolution_sports_are_not_published(self):
        from iptv.sports import event, route, build
        import time
        row = event('球吧', '1', '甲队', '乙队', 'NBA', time.time() - 60)
        row['routes'] = [route(row, '1', 'https://video.test/tiny.m3u8')]
        def sample(url, **kw):
            kw['metrics'].update(height=360, mbps=100, required_mbps=1)
            return .1, []
        with patch('iptv.sports.collect', side_effect=lambda source: [row] if source == '球吧' else []), patch('iptv.sports.probe', side_effect=sample):
            result, report = build()
        self.assertEqual(result['rows'], [])
        self.assertIn('低于体育最低', report['失效线路'][0]['原因'])
