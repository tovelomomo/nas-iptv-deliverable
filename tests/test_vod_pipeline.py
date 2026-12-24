import unittest
from unittest.mock import patch

from iptv.store import DEFAULTS
from iptv.vod import blocked_vod_source, hot_score, inspect_configs, normalized_title, parse_config
from iptv.vod_policy import content_allowed, station_decision
from iptv.worker import cms_sample, complete_site_report, VodCheckError


class VodPipelineTests(unittest.TestCase):
    def test_list_formats(self):
        for value in [b'// note\n{"storeHouse":[{"sourceName":"A","sourceUrl":"https://a.test/dc.txt"}]}',
                      b'[{"name":"B","url":"https://b.test/x"}]',
                      b'{"list":["https://c.test/x"]}',
                      b'A,https://a.test/dc.txt\nhttps://b.test/dc.list']:
            self.assertTrue(parse_config(value)['urls'])
        for value in [b'<html><a href="https://a.test/x">x</a></html>', b'hello https://a.test/x']:
            with self.assertRaises(ValueError):
                parse_config(value)

    @patch('iptv.store.settings', return_value=DEFAULTS)
    def test_nested_warehouses_and_all_endpoints(self, _):
        import json
        contents = {
            'https://a.test/dm.txt': b'{"storeHouse":[{"sourceUrl":"dc.list"},{"sourceUrl":"clan://localhost/x"}]}',
            'https://a.test/dc.list': b'[{"url":"one.json"}]',
            'https://a.test/one.json': json.dumps({'sites': [
                {'name': '电影' + str(i), 'type': 1, 'api': 'https://cms.test/api/' + str(i)}
                for i in range(60)]}).encode(),
        }
        with patch('iptv.vod.fetch', side_effect=lambda url, **kw: (url, contents[url])):
            endpoints, report = inspect_configs(['https://a.test/dm.txt'], check_dependencies=False)
        self.assertEqual(len(endpoints), 60)
        self.assertEqual(report['跳过非网络配置'], 1)
        self.assertEqual(report['未展开子配置'], 0)

    def test_exclusions_take_priority(self):
        for name in ['红果短剧', '玩偶哥哥4K弹幕', '苹果IJK影视', '优酷官', '芒果官', '影视不卡']:
            self.assertTrue(station_decision({'name': name, 'type': 3})[0], name)
        for name in ['热播直播', '歌曲影视', '儿童电影', '网盘4K影视', '课堂', '相声小品', '有声小说']:
            self.assertFalse(station_decision({'name': name, 'type': 3})[0], name)
        self.assertFalse(station_decision({'name': '电视点播', 'key': '直播转点播', 'type': 3})[0])

    def test_arbitrary_plugin_names_pass_blacklist_admission(self):
        for name in ['小站', '蓝色风暴', '壹号资源', '阿狸', '拾光', '宇宙仓']:
            self.assertTrue(station_decision({'name': name, 'type': 3})[0], name)
        for name in ['工具箱', '订阅设置', '公众号福利', '网盘资源', '云盘影视', '扫码登录',
                     '游戏大厅', '小说书架', '有声读物', '音乐现场', '幼儿启蒙', '直播转点播']:
            self.assertFalse(station_decision({'name': name, 'type': 3})[0], name)

    def test_all_five_stages_required(self):
        item = {'vod_id': '1', 'vod_name': '测试影片', 'type_name': '动作片', 'vod_play_url': '播放$https://a.test/v.mp4'}
        home = {'list': [item], 'class': [{'type_id': '2', 'type_name': '动作片'}]}
        with patch('iptv.worker.json_fetch', side_effect=[home, {'list': [item]}, {'list': [item]}]), \
                patch('iptv.worker.cms_section', return_value=([item], 1)), \
                patch('iptv.worker.measure_vod_item', return_value=(item, 1.2)):
            _, _, stats = cms_sample('https://cms.test/api')
        self.assertEqual(set(stats['阶段检查']), {'首页', '分类', '搜索', '详情', '播放'})
        with patch('iptv.worker.json_fetch', side_effect=[home, {'list': []}, {'list': []}]), \
                patch('iptv.worker.cms_section', return_value=([item], 1)):
            with self.assertRaises(VodCheckError) as caught:
                cms_sample('https://cms.test/api')
        self.assertIn('失败', caught.exception.checks['搜索'])
        self.assertIn('未执行', caught.exception.checks['播放'])
        report = {'站点检查': [{'站点': 'a', '_api': 'a'}, {'站点': 'b', '结果': '待运行验证 · JAR'}]}
        complete_site_report(report, {'a': caught.exception})
        self.assertEqual(report['逐站五项通过'], 0)
        self.assertEqual(report['待运行验证插件'], 1)
        self.assertNotIn('_api', report['站点检查'][0])

    def test_hot_score_prefers_consensus_and_hot_content(self):
        low = {'vod_hits_day': 0, 'vod_score': 0, 'vod_time': '2026-01-01 00:00:00'}
        high = {'vod_hits_day': 900, 'vod_hits_week': 600, 'vod_score': 9,
                'vod_time': '2026-12-20 00:00:00'}
        self.assertGreater(hot_score(high, 10, 1), hot_score(low, 1, 20))
        self.assertEqual(normalized_title('庆余年 第二季'), normalized_title('庆余年第二季'))

    def test_adult_content_is_rejected(self):
        self.assertFalse(content_allowed({'vod_name': '示例成人动漫', 'type_name': '卡通动漫'}))
        self.assertFalse(content_allowed({'vod_name': 'Example AV', 'type_name': '卡通动漫'}))
        self.assertTrue(content_allowed({'vod_name': '蓝色星球', 'type_name': '纪录片'}))

    def test_fake_plugin_pass_is_rejected(self):
        from iptv.web import plugin_review_ok
        stages = {'播放': '替代通过 · HTTP可达', '搜索': '通过', '分类': '通过'}
        bad = {'elapsed': 8, '阶段检查': stages,
               '诊断': {'player_errors': ['JSONException: End of input at character 0 of ']}}
        self.assertFalse(plugin_review_ok(bad))
        stages['播放'] = '通过'
        self.assertTrue(plugin_review_ok({'elapsed': 8, '阶段检查': stages}))

    def test_blocked_vod_source_matches_identity(self):
        blocked = {'urls': ['https://www.qlys.cc/api.php/provide/vod/']}
        self.assertTrue(blocked_vod_source('https://www.qlys.cc/api.php/provide/vod/?ac=list', blocked))
        self.assertFalse(blocked_vod_source('https://api.qlys.cc/api.php/provide/vod/', blocked))


if __name__ == '__main__':
    unittest.main()
