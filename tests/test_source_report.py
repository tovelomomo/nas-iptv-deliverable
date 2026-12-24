import unittest

from iptv.source_report import build_report, state_of


class SourceReportTests(unittest.TestCase):
    def setUp(self):
        self.api = 'https://fast.test/api.php/provide/vod/'
        self.catalog = {
            'vod': [self.api],
            'vod_health': {
                self.api: {'已测': 4, '媒体通过': 4, '平均起播探测秒': 1.25,
                           '阶段检查': {key: '通过' for key in ('首页', '分类', '搜索', '详情', '播放')}},
                'https://slow.test/api.php/provide/vod/': {'已测': 4, '媒体通过': 2, '平均起播探测秒': 5.5,
                           '阶段检查': {'首页': '通过', '分类': '通过', '搜索': '首页失败', '详情': '未执行', '播放': '未执行'}},
            },
            'vod_warehouses': [{'id': 'https://cfg.test/list.json', 'name': '测试聚合',
                                'sites': [{'api': self.api, 'name': '快速源'}]}],
        }
        self.plugin_doc = {'records': [
            {'id': 'p1', 'name': '插件通过', 'runtime': 'JS', 'passed': True, 'checked': 100,
             'elapsed': 0.8, 'review': {'ok': True, 'seconds': 0.9},
             '阶段检查': {'播放': '通过', '搜索': '通过', '分类': '通过'}, 'source_ids': [12]},
            {'id': 'p2', 'name': '插件失败', 'runtime': 'JAR', 'passed': False, 'checked': 100,
             'elapsed': 0.2, 'review': {'ok': False, 'seconds': 0.2}, '原因': 'HTTP 401'},
        ]}
        self.source_rows = [
            {'id': 12, 'kind': 'vod_config', 'value': 'https://cfg.test/list.json', 'report': {
                '站点检查': [
                    {'站点': '快速源', '类型': 'CMS', '接口': self.api, '结果': '五项检查通过',
                     '阶段检查': {'播放': '通过 · 视频帧解码'}, '起播秒': 1.25, '媒体通过': '4 / 4'},
                    {'站点': '坏源', '类型': 'CMS', '接口': 'https://slow.test/api.php/provide/vod/',
                     '结果': '未通过 · HTTP 403'},
                    {'站点': '插件通过', '类型': 'JS', '_plugin_id': 'p1', '结果': '三项检查通过'},
                    {'站点': '广告', '类型': '3', '结果': '已过滤 · 排除词'},
                ]
            }}
        ]

    def test_state_of(self):
        self.assertEqual(state_of('五项检查通过'), 'passed')
        self.assertEqual(state_of('三项检查通过'), 'passed')
        self.assertEqual(state_of('未通过 · HTTP 403'), 'failed')
        self.assertEqual(state_of('已过滤 · 排除词'), 'filtered')
        self.assertEqual(state_of('待运行验证 · JAR'), 'pending')

    def test_passed_rows_contain_basic_info_and_speed(self):
        passed, aggregates, summary, agg_map = build_report(self.catalog, self.plugin_doc, self.source_rows)
        cms = next(row for row in passed if row['api'] == self.api)
        self.assertEqual(cms['name'], '快速源')
        self.assertEqual(cms['latency'], 1.25)
        self.assertEqual(cms['media'], '4 / 4')
        self.assertTrue(cms['published'])
        self.assertEqual(cms['warehouses'], ['12'])
        self.assertEqual(agg_map['12']['url'], 'https://cfg.test/list.json')
        self.assertNotIn('https://slow.test/api.php/provide/vod/', [row['api'] for row in passed])
        plugin = next(row for row in passed if row['name'] == '插件通过')
        self.assertEqual(plugin['latency'], 0.9)
        self.assertEqual(plugin['type'], 'JS')
        self.assertEqual(summary['passed'], 2)
        self.assertEqual(summary['published'], 1)

    def test_aggregate_rows_show_pass_fail_and_rate(self):
        passed, aggregates, summary, agg_map = build_report(self.catalog, self.plugin_doc, self.source_rows)
        self.assertEqual(len(aggregates), 1)
        agg = aggregates[0]
        self.assertEqual((agg['total'], agg['passed'], agg['failed'], agg['filtered']), (4, 2, 1, 1))
        self.assertEqual(agg['rate'], 1.07)
        by_name = {row['name']: row for row in agg['entries']}
        self.assertEqual(by_name['坏源']['state'], 'failed')
        self.assertEqual(by_name['插件通过']['latency'], 0.9)
        self.assertEqual(by_name['广告']['state'], 'filtered')
        self.assertEqual(summary['site_passed'], 2)
        self.assertEqual(summary['site_failed'], 1)


    def test_fake_plugin_pass_excluded(self):
        doc = {'records': [
            {'id': 'fake', 'name': '伪通过', 'runtime': 'JAR', 'passed': True, 'checked': 100,
             'elapsed': 1.2, 'review': {'ok': True, 'seconds': 1.2},
             '阶段检查': {'播放': '替代通过 · HTTP可达', '搜索': '通过', '分类': '替代通过 · 搜索结果'}},
        ]}
        passed, aggregates, summary, agg_map = build_report(self.catalog, doc, self.source_rows)
        self.assertNotIn('伪通过', [row['name'] for row in passed])

    def test_blocklist_excludes_sources_and_marks_aggregates(self):
        passed, aggregates, summary, agg_map = build_report(
            self.catalog, self.plugin_doc, self.source_rows,
            {'urls': ['https://slow.test/api.php/provide/vod/'], 'manual_names': ['插件通过']})
        self.assertNotIn('插件通过', [row['name'] for row in passed])
        agg = agg_map['12']
        self.assertEqual(agg['passed'], 1)
        self.assertEqual(agg['blocked'], 2)
        self.assertEqual(agg['failed'], 0)


if __name__ == '__main__':
    unittest.main()
