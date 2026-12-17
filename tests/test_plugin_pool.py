import contextlib
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'tools'))
import plugin_pool
from iptv.vod import plugin_descriptor

class Connection:
    def execute(self,*args,**kwargs):return self
    def fetchall(self):return []

class PluginPoolTests(unittest.TestCase):
    def test_manual_budget_does_not_include_previous_standard_scan(self):
        old={'entries':[], 'standard_seconds':3600}
        self.assertEqual(plugin_pool.job_manifest(old,'')['standard_seconds'],0)
        self.assertEqual(plugin_pool.job_manifest(old,'{"standard_seconds":120}')['standard_seconds'],120)

    def test_mirror_and_parameters_identity(self):
        first=plugin_descriptor({'name':'A','api':'./test.py','type':3,'ext':'{"b":2,"a":1}'},'https://gh-proxy.com/https://raw.githubusercontent.com/org/repo/refs/heads/main/config.json')
        second=plugin_descriptor({'name':'B','api':'./test.py','type':3,'ext':{'a':1,'b':2}},'https://raw.githubusercontent.com/org/repo/main/config.json')
        third=plugin_descriptor({'api':'./test.py','type':3,'ext':{'a':9,'b':2}},'https://raw.githubusercontent.com/org/repo/main/config.json')
        self.assertEqual(first['id'],second['id'])
        self.assertNotEqual(first['id'],third['id'])
    @patch.object(plugin_pool,'db',side_effect=lambda:contextlib.nullcontext(Connection()))
    def test_budget_does_not_claim_to_have_tested(self,_):
        entry={'id':'x','runtime':'PY','api':'https://invalid.test/x.py','name':'电影'}
        scan=plugin_pool.Scan(-1,{'entries':[entry]},0)
        with patch.object(scan,'asset',side_effect=AssertionError('must not fetch after deadline')):
            scan.run_one(entry)
        self.assertEqual(scan.results['x']['status'],'budget')
        self.assertEqual(scan.ran,0)
        self.assertFalse(scan.results['x']['passed'])
    @patch.object(plugin_pool,'db',side_effect=lambda:contextlib.nullcontext(Connection()))
    def test_code_and_parameters_deduplication(self,_):
        entries=[{'id':str(i),'runtime':'PY','api':'https://different.test/'+str(i)+'.py','name':'电影'+str(i),'ext':'same'} for i in range(2)]
        scan=plugin_pool.Scan(-1,{'entries':entries},30)
        source=b'class Spider: pass'
        result={'passed':True,'阶段检查':{name:'通过' for name in plugin_pool.STAGES}}
        with tempfile.TemporaryDirectory() as directory,patch.object(plugin_pool,'ASSETS',Path(directory)), \
                patch.object(plugin_pool.shutil,'copytree'), \
                patch.object(scan,'asset',return_value=(source,hashlib.sha256(source).hexdigest())), \
                patch.object(scan,'docker',return_value=result) as docker:
            for entry in entries:scan.run_one(entry)
        self.assertEqual(docker.call_count,1)
        self.assertEqual(len(scan.results),1)
        self.assertEqual(scan.aliases['0'],scan.aliases['1'])
        self.assertEqual(scan.duplicates,1)
    def test_auto_blocklist_does_not_skip_retesting(self):
        now=1_000_000
        entry={'id':'logical','runtime':'PY','api':'https://a.test/a.py','name':'电影','aliases':['别名']}
        result={'id':'content','name':'电影','aliases':['电影','别名'],'status':'failed',
                '原因':'HTTP 403','passed':False,'checked':now}
        saved={}
        with patch.object(plugin_pool,'read',return_value={'entries':[]}), \
                patch.object(plugin_pool,'publish',side_effect=lambda name,value:saved.update(value)):
            plugin_pool.update_blocklist({'content':result},{'logical':'content'},now)
        blocklist=saved
        self.assertFalse(plugin_pool.entry_blocked(entry,blocklist,now+1))
        self.assertEqual(blocklist['entries'][0]['retries'],1)
    def test_blocklist_does_not_match_display_name(self):
        now=1_000_000
        entry={'id':'other','runtime':'PY','api':'https://a.test/b.py','name':'电影','aliases':[]}
        blocklist={'entries':[{'id':'content','ids':['content'],'next_retry':now+999}]}
        self.assertFalse(plugin_pool.entry_blocked(entry,blocklist,now))
    def test_publication_review_rejects_popup_but_keeps_slow_sources(self):
        stages={name:'通过' for name in plugin_pool.STAGES}
        slow={'passed':True,'elapsed':26,'阶段检查':stages}
        popup={'passed':True,'elapsed':8,'阶段检查':stages,'原因':'扫码验证接口'}
        good={'passed':True,'elapsed':9,'阶段检查':stages}
        self.assertTrue(plugin_pool.review_record(slow)['ok'])
        self.assertFalse(plugin_pool.review_record(popup)['ok'])
        self.assertTrue(plugin_pool.review_record(good)['ok'])
        fallback=dict(good);fallback['阶段检查']={name:('替代通过 · 搜索结果' if name=='分类' else '通过') for name in plugin_pool.STAGES}
        self.assertTrue(plugin_pool.review_record(fallback)['ok'])
    def test_slow_sources_are_dropped_only_above_twenty_lines(self):
        reviews={str(i):{'ok':True,'seconds':16 if i<3 else 5} for i in range(20)}
        self.assertEqual(len(plugin_pool.select_accepted(reviews)),20)
        reviews['20']={'ok':True,'seconds':16}
        self.assertEqual(len(plugin_pool.select_accepted(reviews)),17)
        reviews['21']={'ok':True,'seconds':21}
        self.assertNotIn('21',plugin_pool.select_accepted(reviews))

    def test_manual_name_block_survives_new_source_id(self):
        now=1_000_000
        entry={'id':'new-id','runtime':'JAR','api':'csp_Duboku','name':'独播 • 影视','aliases':[]}
        blocklist={'manual_names':['独播 • 影视'],'entries':[]}
        self.assertTrue(plugin_pool.entry_blocked(entry,blocklist,now))

    def test_passed_plugins_are_removed_from_blocklist(self):
        now=1_000_000
        existing={'entries':[{'id':'content','ids':['content','logical'],'next_retry':now+999}]}
        result={'id':'content','name':'电影','aliases':['电影'],'passed':True}
        saved={}
        with patch.object(plugin_pool,'read',return_value=existing), \
                patch.object(plugin_pool,'publish',side_effect=lambda name,value:saved.update(value)):
            plugin_pool.update_blocklist({'content':result},{'logical':'content'},now)
        self.assertEqual(saved['entries'],[])

if __name__=='__main__':unittest.main()
