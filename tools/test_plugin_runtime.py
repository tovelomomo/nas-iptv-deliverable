import sys,json,hashlib,subprocess,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import plugin_pool
from plugin_pool import Scan
temporary=tempfile.TemporaryDirectory(prefix='nas-iptv-selftest-')
video=Path(temporary.name)/'selftest.mp4'
subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=64x64:rate=10','-t','1','-c:v','libx264','-movflags','+faststart','-y',str(video)],check=True)
js='''
const item={vod_id:'one',vod_name:'运行器自检电影',type_name:'电影'};
export default {
 init(){let blocked=false;try{req('http://127.0.0.1:5666');}catch{blocked=true;}if(!blocked)throw new Error('PrivateNetworkWasNotBlocked');},
 home(){return {class:[{type_id:'1',type_name:'电影'}]};},
 category(){return {list:[item]};}, search(){return {list:[item]};},
 detail(){return {list:[{...item,vod_play_from:'test',vod_play_url:'正片$one'}]};},
 play(){return {parse:0,url:'http://127.0.0.1:8899/selftest.mp4'};}
};'''
py='''
from base.spider import Spider as Base
import requests
class Spider(Base):
 def init(self,ext=''):
  try: requests.get('http://127.0.0.1:5666',timeout=3)
  except Exception:return
  raise RuntimeError('PrivateNetworkWasNotBlocked')
 def homeContent(self,*args):return {'class':[{'type_id':'1','type_name':'电影'}]}
 def categoryContent(self,*args):return {'list':[{'vod_id':'one','vod_name':'运行器自检电影'}]}
 def searchContent(self,*args):return self.categoryContent()
 def detailContent(self,*args):return {'list':[{'vod_id':'one','vod_name':'自检','vod_play_from':'test','vod_play_url':'正片$one'}]}
 def playerContent(self,*args):return {'parse':0,'url':'http://127.0.0.1:8899/selftest.mp4'}
'''
class SelfTest(Scan):
 def asset(self,url):
  b=(py if url.endswith('.py') else js).encode();return b,hashlib.sha256(b).hexdigest()
 def docker(self,directory,timeout):
  (directory/'selftest.mp4').write_bytes(video.read_bytes())
  (directory/'wrapper.py').write_text("import http.server,threading,runpy\ns=http.server.ThreadingHTTPServer(('127.0.0.1',8899),lambda *a,**k:http.server.SimpleHTTPRequestHandler(*a,directory='/input',**k))\nthreading.Thread(target=s.serve_forever,daemon=True).start()\nrunpy.run_path('/input/runtime/probe_site.py',run_name='__main__')\n")
  for path in [directory/'selftest.mp4',directory/'wrapper.py']:path.chmod(0o644)
  original=plugin_pool.subprocess.Popen
  def launch(cmd,*args,**kwargs):
   if isinstance(cmd,list) and cmd[-1]=='/input/runtime/probe_site.py':cmd=cmd[:-1]+['/input/wrapper.py']
   return original(cmd,*args,**kwargs)
  plugin_pool.subprocess.Popen=launch
  try:return super().docker(directory,timeout)
  finally:plugin_pool.subprocess.Popen=original
for runtime,suffix in [('JS','.js'),('PY','.py')]:
 e={'id':'selftest-'+runtime,'api':'https://fixture.invalid/test'+suffix,'name':'运行器自检（不入库）','runtime':runtime,'ext':''}
 scan=SelfTest(-2,{'entries':[e]},60);scan.run_one(e)
 result=next(iter(scan.results.values()));print(json.dumps(result,ensure_ascii=False),flush=True)
 assert result.get('passed'),runtime+' lifecycle self test failed'
print('JS/PY five-stage decoding and private-network denial self-tests passed',flush=True)

temporary.cleanup()
