import unittest
from iptv.lineup import channel_blocked,choose_lineup,channel_sort_key,chinese_channel,healthy_rows
class LineupTests(unittest.TestCase):
    def row(self,name,failed=False):return {'name':name,'key':name,'group':'其他电视台','lines':[{'url':'https://a.test/'+name,'failures':int(failed)}]}
    def test_chinese_priority_and_numeric_cctv(self):
        rows=[self.row(n) for n in ['BBC News','CCTV-10','美国CNN','东方卫视','TVB Jade','CCTV-2']]
        ordered=sorted(rows,key=channel_sort_key)
        self.assertEqual([r['name'] for r in ordered[:2]],['CCTV-2','CCTV-10'])
        self.assertTrue(all(chinese_channel(r) for r in ordered[:4]))
        self.assertFalse(any(chinese_channel(r) for r in ordered[4:]))
        self.assertFalse(chinese_channel(self.row('CNN新闻')))
        self.assertTrue(chinese_channel(self.row('CGTN News')))
    def test_selection_exclusion_and_manual_order(self):
        rows=[self.row(n) for n in ['CCTV-1','CCTV-2','BBC News']]+[self.row('失效频道',True)]
        config={'keywords':[],'line_limit':3,'channel_limit':3,'byte_limit':100000}
        result=choose_lineup(rows,config,{'selected':['BBC News'],'excluded':['CCTV-1']})
        self.assertEqual([r['key'] for r in result],['BBC News'])
        self.assertEqual(len(healthy_rows(rows)),3)
        result=choose_lineup(rows,config,{'selected':['BBC News','CCTV-2'],'manual_order':True,'order':['BBC News','CCTV-2']})
        self.assertEqual([r['key'] for r in result],['BBC News','CCTV-2'])
        result=choose_lineup(rows,config,{'selected':['BBC News','CCTV-2']})
        self.assertEqual([r['key'] for r in result],['CCTV-2','BBC News'])
    def test_channel_keywords_and_explicit_filters(self):
        config={'keywords':[],'channel_block_keywords':['广播','购','电台']}
        self.assertTrue(channel_blocked(self.row('广播电台甲'),config))
        self.assertTrue(channel_blocked(self.row('电视购物'),config))
        self.assertFalse(channel_blocked(self.row('CCTV-1'),config))
        filters={'channels':[{'key':'CCTV-2','name':'CCTV-2'}]}
        self.assertTrue(channel_blocked(self.row('CCTV-2'),{},filters))
    def test_choose_lineup_applies_channel_filters(self):
        from iptv.store import DEFAULTS
        rows=[self.row(name) for name in ['CCTV-1','广播频道','CCTV-2']]
        config=DEFAULTS | {'line_limit':1,'channel_limit':3,'byte_limit':100000}
        result=choose_lineup(rows,config,{'selected':['CCTV-1','广播频道']})
        self.assertEqual([row['key'] for row in result],['CCTV-1'])
    def test_manual_group_override_is_published(self):
        config={'keywords':[],'line_limit':1,'channel_limit':3,'byte_limit':100000}
        result=choose_lineup([self.row('CCTV-1')],config,
                             {'selected':['CCTV-1'],'groups':{'CCTV-1':'央视精选'}})
        self.assertEqual(result[0]['group'],'央视精选')
    def test_live_max_height_caps_4k_lines(self):
        from iptv.store import DEFAULTS
        row = self.row('CCTV-1')
        row['lines'] = [{'url': 'https://a.test/4k', 'height': 2160, 'fps': 50, 'codec': 'hevc'},
                        {'url': 'https://a.test/hd', 'height': 1080, 'fps': 25, 'codec': 'h264'}]
        config = DEFAULTS | {'live_max_height': 1080, 'line_limit': 2}
        result = choose_lineup([row], config, {'selected': ['CCTV-1']})
        self.assertEqual([line['url'] for line in result[0]['lines']], ['https://a.test/hd'])
        config['live_max_height'] = 2160
        result = choose_lineup([row], config, {'selected': ['CCTV-1']})
        self.assertEqual(result[0]['lines'][0]['url'], 'https://a.test/hd')

if __name__=='__main__':unittest.main()
