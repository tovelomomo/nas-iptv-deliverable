import time
import unittest
from unittest.mock import patch
from itsdangerous import URLSafeTimedSerializer

from iptv.sports import build, canonical, eligible, epoch, event, route, speed_key, same_fixture, finished_scoreboard, route_key, rejection


class SportsTests(unittest.TestCase):
    def test_review_rejection_only_affects_exact_fixture_route(self):
        spec = {'source': '豆包', 'id': '1', 'line': '2', 'start': 1000}
        with patch('iptv.store.read', return_value={route_key(spec): {'expires': time.time() + 60, 'reason': '画面错配'}}):
            self.assertEqual(rejection(spec), '画面错配')
            self.assertEqual(rejection(spec | {'start': 2000}), '')
    def test_finished_scoreboard(self):
        self.assertTrue(finished_scoreboard('FT 90:00 YB 0:0 SLO'))
        self.assertTrue(finished_scoreboard('0:0\n\nFT} 9000)'))
        self.assertTrue(finished_scoreboard('FULL TIME'))
        self.assertFalse(finished_scoreboard('BOC 3-0 SAT 14:00 2T'))
        self.assertFalse(finished_scoreboard('GHA 0 0 SOM 17:11 LIVE'))
        self.assertFalse(finished_scoreboard('FTV SPORTS LIVE'))
    def test_fixture_and_speed_policy(self):
        row = event('咖啡', '1', '中国U21', '日本U21', '友谊赛', time.time() - 60)
        self.assertTrue(eligible(row))
        self.assertFalse(eligible(row | {'start': time.time() - 7 * 3600}))
        self.assertNotEqual(canonical('中国U21'), canonical('中国'))
        self.assertNotEqual(canonical('中国女足'), canonical('中国'))
        women = event('球吧', '1', '博卡青年 (女)', '社会体育协会 (女)', '阿根廷女子甲组联赛', time.time() - 60)
        alias = women | {'home': '博卡青年女足', 'away': '社会体育协会女足', 'league': '阿女甲'}
        self.assertTrue(same_fixture(women, alias))
        self.assertFalse(same_fixture(women, alias | {'league': '另一联赛'}))
        self.assertEqual(epoch('2026-11-12 20:00:00'), epoch('2026-11-12T12:00:00Z'))
        self.assertLess(speed_key({'latency': .6, 'mbps': 20, 'required_mbps': 4}),
                        speed_key({'latency': 6, 'mbps': 60, 'required_mbps': 4}))
        self.assertLess(speed_key({'latency': 2, 'mbps': 20, 'required_mbps': 4}),
                        speed_key({'latency': .3, 'mbps': 2, 'required_mbps': 4}))

    def test_merge_keep_alternatives_remove_duplicate_and_expired(self):
        def fixture(source, ident, url):
            row = event(source, ident, '甲队', '乙队', 'NBA', time.time() - 60)
            row['routes'] = [route(row, 'line', url)]
            return row
        data = {'球吧': [fixture('球吧', '1', 'https://video.test/slow.m3u8')],
                '咖啡': [fixture('咖啡', '2', 'https://video.test/fast.m3u8')],
                '大米': [fixture('大米', '3', 'https://video.test/fast.m3u8')]}
        calls = []
        def measure(url, **kwargs):
            calls.append(url)
            kwargs['metrics'].update(mbps=20, required_mbps=4, height=720)
            return (1 if 'fast' in url else 4), []
        with patch('iptv.sports.collect', side_effect=lambda source: data.get(source, [])), patch('iptv.sports.probe', side_effect=measure):
            result, report = build({'routes': {'old-ended': {}, 'retired': {'home': '甲队', 'away': '乙队', 'start': time.time() - 60, 'checked': time.time()}}})
        self.assertEqual(len(result['rows']), 1)
        self.assertEqual(len(result['rows'][0][2]), 2)
        first = result['rows'][0][2][0].split('/')[-1].split('.')[0]
        self.assertEqual(result['routes'][first]['resolved'], 'https://video.test/fast.m3u8')
        self.assertEqual(len(calls), 2)
        self.assertNotIn('old-ended', result['routes'])
        self.assertIn('retired', result['aliases'])
        self.assertNotIn('old-ended', result['aliases'])
        self.assertEqual(report['发布线路'], 2)
        with patch('iptv.sports.collect', side_effect=ValueError('network')):
            with self.assertRaises(ValueError):
                build(result)

    def test_session_fallback_and_expired_endpoint(self):
        from iptv import web
        manifest = {'published': time.time(), 'routes': {'first': {'id': 1}, 'second': {'id': 2}},
                    'rows': [['NBA', '甲 vs 乙', ['/sports/first.m3u8', '/sports/second.m3u8']]]}
        fixture = {'home': '甲', 'away': '乙', 'start': time.time() - 60, 'height': 720}
        for spec in manifest['routes'].values():
            spec.update(fixture)
        manifest['aliases'] = {'retired': fixture | {'expires': time.time() + 60}}
        def resolve(spec):
            if spec['id'] == 1:
                raise ValueError('session expired')
            return 'https://video.test/live.m3u8'
        with patch.object(web, 'read', return_value=manifest), patch('iptv.sports.resolve', side_effect=resolve), patch.object(web, 'SPORT_RESOLVED', {}):
            client = web.app.test_client()
            response = client.get('/sports/first.m3u8')
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.location, 'https://video.test/live.m3u8')
            self.assertEqual(client.get('/sports/retired.m3u8').status_code, 302)
            self.assertEqual(client.get('/sports/ended.m3u8').status_code, 404)

    def test_ended_session_reuses_signed_variant(self):
        from iptv import web
        from flask import Response
        spec = {'source': '球吧', 'id': '1', 'line': '2', 'start': time.time() - 600,
                'home': '甲', 'away': '乙', 'height': 720, 'proxy': True,
                'variant_url': 'https://cdn.test/signed.m3u8'}
        manifest = {'published': time.time(), 'routes': {'first': spec},
                    'rows': [['其他体育', '甲 vs 乙', ['/sports/first.m3u8']]]}
        with patch.object(web, 'read', return_value=manifest), patch('iptv.sports.resolve', side_effect=ValueError('比赛已结束')), \
             patch.object(web, 'SPORT_RESOLVED', {}), patch.object(web, 'sports_media_response', return_value=Response('ok')) as media:
            self.assertEqual(web.app.test_client().get('/sports/first.m3u8').status_code, 200)
            self.assertEqual(media.call_args.args[0], 'https://cdn.test/signed.m3u8')

    def test_header_proxy_rewrites_playlist_key_map_and_segments(self):
        from iptv import web
        signer = URLSafeTimedSerializer('test-secret', salt='sports-media-v1')
        body = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:6,\npart.ts\n'
        with web.app.test_request_context('/sports/test.m3u8'), patch.object(web, 'fetch', return_value=('https://video.test/path/live.m3u8', body)):
            response = web.sports_media_response('https://video.test/live.m3u8', 'https://site.test/', signer)
            text = response.get_data(as_text=True)
            self.assertNotIn('URI="key.bin"', text)
            self.assertNotIn('\npart.ts', text)
            token = text.splitlines()[-1].split('/sports/media/')[1]
            item = signer.loads(token)
            self.assertEqual(item['url'], 'https://video.test/path/part.ts')
            self.assertEqual(item['referer'], 'https://site.test/')
        with patch.object(web, 'sports_signer', return_value=signer), patch.object(web, 'fetch') as fetch:
            self.assertEqual(web.app.test_client().get('/sports/media/forged').status_code, 403)
            fetch.assert_not_called()
