import copy
import unittest

from tools.jar_probe import convert


class JarPublicationTests(unittest.TestCase):
    def setUp(self):
        self.entry = {'id': 'one', 'name': '影视', 'runtime': 'JAR', 'source_ids': [1]}
        self.raw = {'id': 'one', 'entry_ids': ['one'], 'content_id': 'content',
                    'passed': True, 'site': {'api': 'csp_Test', 'jar': '/plugin-assets/test.jar'},
                    'stages': {name: '通过' for name in ('播放', '搜索', '分类')}}

    def test_desktop_success_cannot_enter_nas_subscription(self):
        rows = convert({'execution_host': 'desktop-android-tv', 'records': [self.raw]}, [self.entry])
        self.assertFalse(rows[0]['passed'])
        self.assertNotIn('site', rows[0])

    def test_player_resolution_without_video_decode_does_not_pass(self):
        raw = copy.deepcopy(self.raw)
        raw['stages'].pop('播放')
        rows = convert({'execution_host': 'nas-android', 'records': [raw]}, [self.entry])
        self.assertFalse(rows[0]['passed'])
        self.assertNotIn('site', rows[0])

    def test_aliases_share_one_result_and_untested_remain_pending(self):
        alias = self.entry | {'id': 'alias', 'name': '别名', 'source_ids': [2]}
        pending = self.entry | {'id': 'pending'}
        raw = self.raw | {'entry_ids': ['one', 'alias']}
        rows = convert({'execution_host': 'nas-android', 'records': [raw]}, [self.entry, alias, pending])
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]['passed'])
        self.assertEqual(rows[0]['source_ids'], [1, 2])
        self.assertEqual(rows[1]['status'], 'budget')

    def test_hung_android_is_not_reported_as_dead_station(self):
        raw = self.raw | {'passed': False, 'error': 'TimeoutExpired: adb',
                          'site_status': 'Android运行环境无响应，源未判定'}
        rows = convert({'execution_host': 'nas-android', 'records': [raw]}, [self.entry])
        self.assertEqual(rows[0]['status'], 'unverified')
