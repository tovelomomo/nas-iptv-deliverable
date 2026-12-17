import contextlib
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from iptv.vod import aggregate_playback, matching_short_series, playback_routes, short_presentation


def series(count=63, year='2025'):
    return {'vod_id': 'series', 'vod_name': '测试短剧', 'type_name': '短剧', 'vod_year': year,
            'vod_play_url': '#'.join(f'第{i:02}集$https://video.test/{i}.m3u8' for i in range(1, count + 1))}


def compilation():
    return {'vod_id': 'full', 'vod_name': '测试短剧', 'type_name': '短剧', 'vod_year': '2026',
            'vod_total': 63, 'vod_remarks': '完结', 'vod_play_url': '全集$https://video.test/full.m3u8#'}


class ShortEpisodesTests(unittest.TestCase):
    def test_cached_search_detail_avoids_network_and_slow_source_is_bounded(self):
        from iptv import web
        with tempfile.TemporaryDirectory() as directory:
            @contextlib.contextmanager
            def database():
                with sqlite3.connect(Path(directory) / 'test.db') as conn:
                    yield conn
            with patch.object(web, 'db', database):
                with database() as conn:
                    web.cache_vod_rows(conn, 'https://cached.test', [series()])
                with patch.object(web, 'cms_read', side_effect=AssertionError('重复访问上游')):
                    rows = web.cached_vod_details([('https://cached.test', 'series')])
                    self.assertEqual(len(playback_routes(rows[0])[0]), 63)
                release = threading.Event()
                def fetch(query):
                    if query[0] == 'https://slow.test':
                        release.wait(2)
                    return [series()]
                try:
                    with patch.object(web, 'cms_read', side_effect=fetch):
                        started = time.monotonic()
                        rows = web.cached_vod_details([('https://fast.test', 'series'), ('https://slow.test', 'series')], budget=.05)
                        # Leave CPU/disk scheduling margin on the NAS, while staying below
                        # the blocked source's two-second wait.
                        self.assertLess(time.monotonic() - started, 1.5)
                        self.assertTrue(rows)
                        with web.VOD_PENDING_LOCK:
                            pending = list(web.VOD_PENDING.values())
                        release.set()
                        for future in pending:
                            future.result(timeout=2)
                finally:
                    release.set()

    def test_full_episode_routes_win_and_mirrors_are_removed(self):
        merged = aggregate_playback([compilation(), series(), series()])
        routes = playback_routes(merged)
        self.assertEqual([len(route) for route in routes], [63, 1])
        self.assertEqual(routes[0][-1][0], '第63集')
        self.assertIn('分集', merged['vod_play_from'].split('$$$')[0])
        self.assertIn('63集', short_presentation(series())['vod_remarks'])

    def test_compilation_is_not_fabricated_into_episodes(self):
        self.assertEqual(len(playback_routes(compilation())[0]), 1)
        self.assertEqual(short_presentation(compilation())['vod_remarks'], '全集合集·63集合一')
        self.assertTrue(matching_short_series(compilation(), series()))
        self.assertFalse(matching_short_series(compilation(), series(62)))
        self.assertFalse(matching_short_series(compilation(), series() | {'vod_name': '测试短剧续集'}))
        self.assertFalse(matching_short_series(compilation() | {'vod_actor': '甲'}, series() | {'vod_actor': '乙'}))

    def test_http_detail_expands_and_refresh_keeps_discovered_provider(self):
        from iptv import web
        first, second = 'https://one.test/api', 'https://two.test/api'
        catalog = {'vod': [first, second], 'vod_home': {first: [compilation()], second: []}}
        with tempfile.TemporaryDirectory() as directory:
            @contextlib.contextmanager
            def database():
                with sqlite3.connect(Path(directory) / 'test.db') as conn:
                    yield conn
            def read_cms(query):
                base, params = query
                if base == first:
                    return [compilation()]
                return [series()] if params.get('wd') or params.get('ids') == 'series' else []
            with patch.object(web, 'db', database), patch.object(web, 'read', return_value=catalog), \
                    patch.object(web, 'cms_read', side_effect=read_cms):
                client = web.app.test_client()
                home = client.get('/vod/yingshicang/short').get_json()
                self.assertEqual(home['list'], [])
                self.assertEqual([row['type_name'] for row in home['class']], ['分集短剧', '全集合集'])
                listing = client.get('/vod/yingshicang/short?t=short_compilations').get_json()['list']
                item_id = listing[0]['vod_id']
                detail = client.get('/vod/yingshicang/short', query_string={'ids': item_id}).get_json()['list'][0]
                self.assertEqual(len(playback_routes(detail)[0]), 63)
                client.get('/vod/yingshicang/short?t=short_compilations')
                with database() as conn:
                    refs = json.loads(conn.execute('SELECT items FROM vod_index WHERE id=?', (item_id,)).fetchone()[0])
                self.assertIn([second, 'series'], refs)
                detail = client.get('/vod/yingshicang/short', query_string={'ids': item_id}).get_json()['list'][0]
                self.assertEqual(len(playback_routes(detail)[0]), 63)


if __name__ == '__main__':
    unittest.main()
