import unittest
from unittest.mock import patch
from iptv import web


class SearchStabilityTests(unittest.TestCase):
    def test_search_sources_dedup_host_and_rank_by_health(self):
        sources = [
            'https://slow.test/api.php/provide/vod/',
            'https://fast.test/api.php/provide/vod/',
            'https://fast.test/provide/vod',
            'https://mid.test/api.php/provide/vod/',
        ]
        health = {'https://fast.test/api.php/provide/vod/': {'平均起播探测秒': 1},
                  'https://slow.test/api.php/provide/vod/': {'平均起播探测秒': 9},
                  'https://mid.test/api.php/provide/vod/': {'平均起播探测秒': 4}}
        self.assertEqual(web.search_sources(sources, health, limit=2),
                         ['https://fast.test/api.php/provide/vod/', 'https://mid.test/api.php/provide/vod/'])
        self.assertEqual(len(web.search_sources(sources, health)), 3)

    def test_cms_read_honors_timeout_override(self):
        with patch.object(web, 'json_fetch', return_value={'list': [{'vod_id': 1}]}) as fetch:
            self.assertEqual(web.cms_read(('https://a.test/api', {'wd': 'x'}, 4)), [{'vod_id': 1}])
            self.assertEqual(fetch.call_args.kwargs['timeout'], 4)

    def test_plugin_sites_do_not_join_client_search(self):
        plugin = {'key': 'nas-plugin-abc', 'name': '插件站', 'type': 3,
                  'api': 'csp_Abc', 'searchable': 1, 'quickSearch': 1, 'filterable': 1}
        record = {'passed': True, 'name': '插件站', 'id': 'abc', 'elapsed': 6,
                  'checked': __import__('time').time(), 'source_ids': [1],
                  '阶段检查': {'播放': '通过', '搜索': '通过', '分类': '通过'},
                  'site': plugin, 'review': {'ok': True}}
        catalog = {'vod': [], 'vod_sections': {}}
        with patch.object(web, 'read', side_effect=lambda name, default: {
            'catalog.json': catalog, 'plugin-results.json': {'records': [record]},
            'plugin-review.json': {}, 'plugin-blocklist.json': {}, 'hongguo-plugin.json': {}}.get(name, default)), \
                patch.object(web, 'db') as db, \
                patch.object(web, 'settings', return_value={'vod_plugin_limit': 60}):
            db.return_value.__enter__.return_value.execute.return_value.__iter__.return_value = iter([(1,)])
            data = web.app.test_client().get('/yingshicang-vod.json').get_json()
        sites = data['sites']
        self.assertEqual(sites[0]['searchable'], 1)
        self.assertEqual(len(sites), 2)
        self.assertEqual(sites[1]['searchable'], 0)
        self.assertEqual(sites[1]['quickSearch'], 0)


    def test_empty_search_not_cached(self):
        catalog = {'vod': ['https://a.test/api.php/provide/vod/'], 'vod_health': {}, 'vod_links': []}
        with patch.object(web, 'read', side_effect=lambda name, default: catalog if name == 'catalog.json' else default), \
                patch.object(web, 'cms_read', return_value=[]), \
                patch.object(web, 'db') as db:
            conn = db.return_value.__enter__.return_value
            conn.execute.return_value.fetchone.return_value = None
            web.app.test_client().get('/vod?wd=绝无此片')
            sqls = [str(call.args[0]) for call in conn.execute.call_args_list]
            self.assertFalse(any('INSERT OR REPLACE INTO vod_search_cache' in sql for sql in sqls))


if __name__ == '__main__':
    unittest.main()
