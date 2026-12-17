"""Bounded JAR compatibility pilot. Does not publish unverified stations."""
import base64,json,os,random,subprocess,sys,time,socketserver,threading,fcntl,hashlib
from pathlib import Path
from collections import OrderedDict
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from iptv.core import fetch,probe
from iptv.store import read,publish,PUBLIC
from iptv.vod import canonical_asset
ROOT=Path(__file__).resolve().parents[2];NAME='iptv-android-probe'
LOCAL_ADB=os.getenv('IPTV_PROBE_ADB')
APK=Path(os.getenv('IPTV_PROBE_APK',str(ROOT/'tools/android-probe/build/probe.apk')))
SERIAL=os.getenv('IPTV_PROBE_SERIAL','emulator-5554')
def docker(*args,input=None,timeout=30):
 return subprocess.run(['docker','exec',*(['-i'] if input is not None else []),NAME,*args],input=input,capture_output=True,timeout=timeout)
def adb(*args,input=None,timeout=30):
 if LOCAL_ADB:return subprocess.run([LOCAL_ADB,'-s',SERIAL,*args],input=input,capture_output=True,timeout=timeout)
 return docker('adb',*args,input=input,timeout=timeout)
def main():
 if LOCAL_ADB:
  name=adb('emu','avd','name').stdout.decode(errors='replace').splitlines()
  if not name or name[0]!=os.getenv('IPTV_PROBE_AVD','iptv-test-tv'):raise RuntimeError('Selected emulator is not the dedicated IPTV AVD; refusing to install')
 if adb('shell','getprop','sys.boot_completed').stdout.strip()!=b'1':raise RuntimeError('Android has not finished booting')
 if not LOCAL_ADB:subprocess.run(['docker','cp',str(APK),NAME+':/tmp/probe.apk'],check=True,capture_output=True)
 installed=adb('install','-r',str(APK) if LOCAL_ADB else '/tmp/probe.apk',timeout=90)
 if b'Success' not in installed.stdout:raise RuntimeError(installed.stdout.decode(errors='replace')+installed.stderr.decode(errors='replace'))
 adb('shell','settings','put','global','http_proxy','10.0.2.2:'+os.getenv('IPTV_PROBE_PROXY_PORT','8080'))
 entries=[r for r in (json.loads(Path(os.environ['IPTV_PROBE_INPUT']).read_text()) if os.getenv('IPTV_PROBE_INPUT') else read('plugin-candidates.json',{})).get('entries',[]) if r.get('runtime')=='JAR']
 random.Random(20261116).shuffle(entries)
 # Cover distinct loaders/JARs before trying many rules from the same package.
 entries.sort(key=lambda r: (r.get('jar',''),r.get('api','')))
 selected=[];families=set()
 for row in entries:
  family=(canonical_asset(row.get('jar','')),row.get('api'),json.dumps(row.get('ext',''),sort_keys=True,ensure_ascii=False))
  if family not in families:families.add(family);selected.append(row)
 cache=OrderedDict();download_errors={};records=[];identity_results={};finished=0;duplicates=0;started=time.time();targets=[]
 host='desktop-android-tv' if LOCAL_ADB else 'nas-android'
 def save(completed):
  publish('jar-pilot.json',{'started':started,'updated':time.time(),'records':records,'completed':completed,'execution_host':host,'target_count':len(targets),'tested_count':finished,'unique_results':len(records),'duplicate_aliases':duplicates,'remaining_count':max(0,len(targets)-finished),'formal':os.getenv('IPTV_PROBE_EXPORT')=='1' and not LOCAL_ADB,'runtime_note':'电脑兼容性复测，不代表NAS验证通过' if LOCAL_ADB else 'NAS正式逐站检测，只有播放、搜索、分类三项及视频解码全部通过才发布' if os.getenv('IPTV_PROBE_EXPORT')=='1' else 'NAS隔离试点，尚未加入正式订阅'})
 only=set(sys.argv[1].split(',')) if len(sys.argv)>1 else None
 limit=int(os.getenv('IPTV_PROBE_LIMIT','20'));budget=min(18000,int(os.getenv('IPTV_PROBE_SECONDS','18000')))
 targets=[r for r in selected if only is None or r['id'] in only]
 if limit>0:targets=targets[:limit]
 save(False)
 for row in targets:
  if time.time()-started>=budget:break
  runtime_fault=False;finished+=1
  result={'id':row['id'],'name':row['name'],'runtime':'JAR','checked':time.time(),'passed':False,'site_status':'未验证','failed_stage':'插件下载','entry_ids':[row['id']],'aliases':list(row.get('aliases') or [row['name']])}
  try:
   address=row.get('jar','').split(';md5;')[0]
   if address in download_errors:raise ValueError(download_errors[address])
   if address not in cache:
    err=None
    for url in dict.fromkeys([address,canonical_asset(address)]):
     try:
      body=fetch(url,limit=20_000_000,timeout=12)[1]
      if not body.startswith((b'PK',b'dex\n')):raise ValueError('NotDexJarArchive')
      cache[address]=body
      while sum(map(len,cache.values()))>64_000_000:cache.popitem(last=False)
      break
     except Exception as e:err=e
    if address not in cache:
     download_errors[address]=str(err)[:400]
     raise err
   identity=hashlib.sha256(json.dumps([hashlib.sha256(cache[address]).hexdigest(),row['api'],row.get('ext','')],sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]
   if identity in identity_results:
    previous=identity_results[identity]
    previous['entry_ids'].append(row['id'])
    previous['aliases']=list(dict.fromkeys(previous['aliases']+result['aliases']))
    duplicates+=1;save(False)
    print(json.dumps({'name':row['name'],'same_content_as':previous['name']},ensure_ascii=False),flush=True)
    continue
   result['content_id']=identity
   identity_results[identity]=result
   result['failed_stage']='加载'
   adb('shell','am','force-stop','org.moyo.iptvprobe')
   adb('shell','run-as','org.moyo.iptvprobe','mkdir','-p','files')
   adb('shell','run-as','org.moyo.iptvprobe','rm','-f','files/result.json','files/progress.json','files/site.jar')
   pushed=adb('shell','run-as org.moyo.iptvprobe sh -c "cat > files/site.jar"',input=cache[address])
   if pushed.returncode:raise RuntimeError('JarCopyFailed '+pushed.stderr.decode(errors='replace')[:100])
   spec={'api':row['api'],'ext':json.dumps(row.get('ext'),ensure_ascii=False) if isinstance(row.get('ext'),dict) else row.get('ext',''),
         'probe_urls':','.join(str(row[key]) for key in ('config','jar') if row.get(key))}
   encoded=base64.b64encode(json.dumps(spec,ensure_ascii=False).encode()).decode()
   adb('shell','am','start','-n','org.moyo.iptvprobe/.MainActivity','--es','spec',encoded)
   deadline=time.monotonic()+min(180,int(os.getenv('IPTV_JAR_SITE_SECONDS','180')),max(1,budget-(time.time()-started)))
   while time.monotonic()<deadline:
    output=adb('shell','run-as','org.moyo.iptvprobe','head','-c','1048577','files/result.json')
    if len(output.stdout)>1048576:raise ValueError('PluginOutputLimit')
    if output.returncode==0 and output.stdout.startswith(b'{'):break
    time.sleep(1)
   else:
    checkpoint=adb('shell','run-as','org.moyo.iptvprobe','head','-c','1048576','files/progress.json',timeout=5)
    try:
     progress=json.loads(checkpoint.stdout)
     result.update(stages=progress.get('stages',{}),stage_ms=progress.get('stage_ms',{}),failed_stage=progress.get('active_stage','加载'))
    except (ValueError,TypeError):pass
    raise TimeoutError('AndroidSiteTimeout')
   parsed=json.loads(output.stdout);result.update(parsed)
   raw_stages=parsed.get('stages',{})
   result['stages']={'播放':raw_stages.get('播放',raw_stages.get('播放解析','未执行')),
                     '搜索':raw_stages.get('搜索','未执行'),'分类':raw_stages.get('分类','未执行')}
   if not parsed.get('error'):result['failed_stage']='播放'
   player=parsed.get('player',{});url=player.get('url','')
   if not parsed.get('error') and url.startswith(('http://','https://')):
    headers=player.get('header',{})
    if isinstance(headers,str):
     try:headers=json.loads(headers)
     except ValueError:headers={}
    if not isinstance(headers,dict):headers={}
    result['stages']['播放']='未通过'
    result['failed_stage']='播放'
    try:
     probe(url,fingerprint=False,decode=True,headers=headers,allow_private=True)
     result['stages']['播放']='通过'
     result.pop('failed_stage',None)
    except Exception as exc:
     result['error']=type(exc).__name__+': '+str(exc)[:300]
   elif not parsed.get('error') and not str(result['stages'].get('播放','')).startswith(('通过','替代通过')):
    result['site_status']='需要客户端解析或非公网直链，未通过播放'
   if not parsed.get('error') and all(str(result['stages'].get(s,'')).startswith(('通过','替代通过')) for s in ['播放','搜索','分类']):
    result['passed']=True;result['failed_stage']=None
    result['site_status']='三项及视频解码全部通过' if url else '三项通过（HTTP兜底，播放未解码）'
    if not LOCAL_ADB and os.getenv('IPTV_PROBE_EXPORT')=='1':
     digest=hashlib.sha256(cache[address]).hexdigest()
     assets=PUBLIC/'plugin-assets';assets.mkdir(exist_ok=True)
     asset=assets/(digest+'.jar')
     if not asset.exists():
      temporary=asset.with_suffix('.jar.tmp');temporary.write_bytes(cache[address]);temporary.replace(asset)
     native_ext=row.get('ext','')
     preferred=parsed.get('selected_origin')
     if isinstance(native_ext,str) and preferred in native_ext.split(','):
      native_ext=','.join([preferred]+[value for value in native_ext.split(',') if value!=preferred])
     result['site']={'key':'nas-plugin-'+row['id'],'name':row['name'],'type':3,'api':row['api'],
                     'ext':native_ext,'jar':'/plugin-assets/'+asset.name,
                     'searchable':1,'quickSearch':1,'filterable':1}
  except Exception as e:
   result['error']=type(e).__name__+': '+str(e)[:300]
   runtime_fault=isinstance(e,subprocess.TimeoutExpired)
   if runtime_fault:result['site_status']='Android运行环境无响应，源未判定'
  error=result.get('error','')
  if error and not runtime_fault:
   if 'NotDexJarArchive' in error:
    result['site_status']='插件包装格式暂不兼容，未执行'
    result['failed_stage']='插件格式'
   elif any(k in error for k in ('NoClassDefFoundError','ClassNotFoundException','NoSuchMethodError','NoSuchMethodException','UnsatisfiedLinkError','VerifyError')):result['site_status']='宿主兼容性未通过，不能判定源失活'
   elif any(k in error for k in ('Timeout','timed out','网络请求失败','gaierror')):result['site_status']='检测超时，未确认可用'
   else:result['site_status']='检测未通过'
  result['elapsed']=round(time.time()-result['checked'],2)
  records.append(result)
  save(False)
  print(json.dumps({k:v for k,v in result.items() if k!='player'},ensure_ascii=False),flush=True)
  if runtime_fault:break
 save(True)
if __name__=='__main__':
 path=ROOT/'data/android-probe-proxy';path.mkdir(exist_ok=True)
 lock=open(path/'pilot.lock','w');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 sys.path.insert(0,str(ROOT/'tools/plugin-runtime'))
 from network_proxy import Proxy
 sock=path/'proxy.sock'
 try:sock.unlink()
 except FileNotFoundError:pass
 class Server(socketserver.ThreadingUnixStreamServer):daemon_threads=True
 class TCPServer(socketserver.ThreadingTCPServer):daemon_threads=True;allow_reuse_address=True
 server=TCPServer(('127.0.0.1',int(os.getenv('IPTV_PROBE_PROXY_PORT','8080'))),Proxy) if LOCAL_ADB else Server(str(sock),Proxy)
 if not LOCAL_ADB:os.chmod(sock,0o666)
 threading.Thread(target=server.serve_forever,daemon=True).start()
 if not LOCAL_ADB:
  subprocess.run(['docker','cp',str(ROOT/'tools/android-probe/relay.py'),NAME+':/tmp/relay.py'],check=True,capture_output=True)
  docker('sh','-c','pgrep -f "^python3 /tmp/relay.py$" >/dev/null || python3 /tmp/relay.py >/tmp/proxy.log 2>&1 &')
 try:main()
 finally:
  try:
   adb('shell','settings','delete','global','http_proxy',timeout=5)
   adb('shell','am','force-stop','org.moyo.iptvprobe',timeout=5)
  except subprocess.TimeoutExpired:pass
  finally:server.shutdown();server.server_close();sock.unlink(missing_ok=True)

