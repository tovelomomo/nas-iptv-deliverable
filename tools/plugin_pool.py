"""NAS-side queue consumer for bounded, isolated plugin health checks.

Run from the project directory. Docker access stays on the host, outside all
untrusted plugin containers. No Docker socket or NAS data is mounted in them.
"""
import argparse,concurrent.futures,fcntl,hashlib,json,os,re,selectors,shutil,socketserver,subprocess,sys,tempfile,threading,time
from pathlib import Path
from urllib.parse import urlsplit,quote
sys.path.insert(0,str(Path.cwd()))
from iptv.core import fetch
from iptv.store import db,read,publish,DATA,PUBLIC
from iptv.vod import canonical_asset,config_link

RUNTIME=Path(__file__).parent/'plugin-runtime'
sys.path.insert(0,str(RUNTIME))
from network_proxy import Proxy
ASSETS=PUBLIC/'plugin-assets'
try: ASSETS.mkdir(parents=True,exist_ok=True)
except FileExistsError: pass
CACHE=DATA/'plugin-cache'
try: CACHE.mkdir(parents=True,exist_ok=True)
except FileExistsError: pass
BLOCK_SECONDS=7*86400
MAX_LINES=20
MAX_SECONDS=20
SLOW_SECONDS=15
POPUP_MARKERS=('验证接口','请输入验证码','扫码','二维码','qrcode','captcha','verification',
               'verify/api.php','HTMLInsteadOfPlugin')
STAGES=('播放','搜索','分类')
IMPORT=re.compile(r'\bimport\s*(?:(?P<prefix>[^\'";()]{1,1000}?)\s*from\s*)?[\'"](?P<url>[^\'"]+)[\'"]\s*;?')


def failure(reason,kind='failed'):
    return {'passed':False,'status':kind,'阶段检查':{name:'未执行 · '+reason for name in STAGES},'原因':reason}


class Scan:
    def __init__(self,job_id,manifest,budget):
        self.job=job_id;self.manifest=manifest;self.started=time.time();self.timer=time.monotonic()
        self.budget=budget
        self.baseline=float(manifest.get('standard_seconds',0));self.deadline=self.timer+max(0,budget-self.baseline)
        self.lock=threading.Lock();self.fetch_locks={};self.fetched={};self.results={};self.aliases={};self.events={}
        self.finished=0;self.total=len(manifest['entries']);self.runnable=0;self.ran=0;self.duplicates=0
    def remaining(self):return self.deadline-time.monotonic()
    def asset(self,url):
        if self.remaining()<=0:raise TimeoutError('OverallBudget')
        canonical=canonical_asset(url)
        with self.lock:lock=self.fetch_locks.setdefault(canonical,threading.Lock())
        with lock:
            if canonical in self.fetched:return self.fetched[canonical]
            candidates=list(dict.fromkeys([url,canonical]))
            error=None
            for target in candidates:
                try:
                    _,body=fetch(quote(target,safe=':/?%&=+#@'),limit=4_000_000,timeout=min(12,max(1,self.remaining())))
                    if body.lstrip().startswith((b'<!DOCTYPE',b'<html',b'<HTML')):raise ValueError('HTMLInsteadOfPlugin')
                    digest=hashlib.sha256(body).hexdigest();path=CACHE/digest;path.write_bytes(body)
                    self.fetched[canonical]=(body,digest);return body,digest
                except Exception as exc:error=exc
            raise error
    def module(self,url,directory,modules,depth=0):
        if depth>8 or len(modules)>32:raise ValueError('ModuleDependencyLimit')
        canonical=canonical_asset(url)
        if canonical in modules:return modules[canonical]
        body,digest=self.asset(url);filename=digest+'.mjs';public=digest+'.js'
        modules[canonical]=(filename,public)
        text=body.decode('utf-8-sig')
        def replace(match,host):
            start=text.rfind('\n',0,match.start())+1
            if text[start:match.start()].lstrip().startswith('//'):return match[0]
            name=match['url'];base=name.rsplit('/',1)[-1]
            vendor={'cheerio.min.js':'cheerio-compat.mjs','crypto-js.js':'crypto-shim.mjs',
                    'jsencrypt.js':'crypto-shim.mjs','gbk.js':'gbk.mjs','模板.js':'templates.mjs'}
            if host and base in vendor:
                target='./runtime/vendor/'+vendor[base]
            elif name.startswith('assets://'):
                if host:raise ValueError('UnsupportedAndroidAsset')
                return match[0]
            else:
                dependency=config_link(url,name)
                child,asset=self.module(dependency,directory,modules,depth+1)
                target='./'+(child if host else asset)
            prefix=match['prefix']
            return 'import '+(prefix.strip()+' from ' if prefix else '')+json.dumps(target)+';'
        host=IMPORT.sub(lambda m:replace(m,True),text)
        public_body=IMPORT.sub(lambda m:replace(m,False),text)
        (directory/filename).write_text(host)
        public=hashlib.sha256(public_body.encode()).hexdigest()+'.js'
        modules[canonical]=(filename,public)
        if not (ASSETS/public).exists():
            temporary=ASSETS/(public+'.'+str(threading.get_ident())+'.tmp');temporary.write_text(public_body);temporary.replace(ASSETS/public)
        return filename,public
    def docker(self,directory,timeout):
        name='iptv-site-probe-'+directory.name
        command=['docker','run','--rm','--name',name,'--network','none','--read-only','--cap-drop','ALL',
            '--security-opt','no-new-privileges','--pids-limit','96','--memory','384m','--cpus','0.75',
            '--user','65534:65534','--log-driver','none','--tmpfs','/tmp:rw,nosuid,nodev,size=64m',
            '--mount','type=bind,source='+str(directory.resolve())+',target=/input,readonly',
            'iptv-plugin-probe:local','python','-B','-u','/input/runtime/probe_site.py']
        process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        data=bytearray();end=time.monotonic()+timeout
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout,selectors.EVENT_READ)
                while process.poll() is None or selector.get_map():
                    if time.monotonic()>=end:raise TimeoutError('SiteTimeout')
                    for key,_ in selector.select(timeout=min(1,max(.01,end-time.monotonic()))):
                        chunk=os.read(key.fd,8192)
                        if not chunk:selector.unregister(key.fileobj);continue
                        data.extend(chunk)
                        if len(data)>131072:raise ValueError('PluginOutputLimit')
            process.wait(timeout=5)
            for line in reversed(data.decode('utf-8','replace').splitlines()):
                try:
                    result=json.loads(line)
                    if isinstance(result,dict) and '阶段检查' in result:return result
                except ValueError:continue
            return failure('运行器未返回有效检测结果')
        finally:
            if process.poll() is None:process.kill()
            subprocess.run(['docker','stop','-t','1',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=8)
            process.wait(timeout=5)
    def run_one(self,entry):
        key=entry['id'];runtime=entry['runtime'];owner=False;content_id=key;started=time.monotonic();record=None
        try:
            if self.remaining()<=0:
                record=failure('本轮总预算已用尽，未执行','budget');return
            if runtime not in ('PY','JS'):
                record=failure('需要兼容的 Android JAR 执行环境','unsupported');return
            with self.lock:self.runnable+=1
            body,code_hash=self.asset(entry['api'])
            rule_body=None;rule_hash=''
            ext=entry.get('ext') or ''
            if runtime=='JS' and isinstance(ext,str) and re.search(r'\.js(?:$|\?)',ext):
                rule_body,rule_hash=self.asset(ext)
            identity=[runtime,code_hash,rule_hash,ext if rule_body is None else '',
                      canonical_asset(entry['api']) if (runtime=='PY' and re.search(rb'^\s*(?:from\s+\.|import\s+\.)',body,re.M)) or (runtime=='JS' and re.search(rb'import[^\n;]*[\'"]\.',body)) else '']
            content_id=hashlib.sha256(json.dumps(identity,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]
            with self.lock:
                self.aliases[key]=content_id
                if content_id in self.events:
                    event=self.events[content_id];self.duplicates+=1
                else:
                    event=self.events[content_id]=threading.Event();owner=True
            if not owner:
                event.wait(timeout=max(0,self.remaining()));return
            with tempfile.TemporaryDirectory(prefix='nas-plugin-') as temp:
                directory=Path(temp);directory.chmod(0o755)
                shutil.copytree(RUNTIME,directory/'runtime')
                for path in directory.rglob('*'):
                    try: path.chmod(0o755 if path.is_dir() else 0o644)
                    except OSError: pass
                spec={'runtime':runtime,'ext':ext}
                native={'key':'nas-plugin-'+content_id,'name':entry['name'],'type':3,'searchable':1,'quickSearch':1,'filterable':1}
                if runtime=='PY':
                    (directory/'plugin.py').write_bytes(body)
                    if not (ASSETS/(code_hash+'.py')).exists():
                        temporary=ASSETS/(code_hash+'.'+str(threading.get_ident())+'.tmp');temporary.write_bytes(body);temporary.replace(ASSETS/(code_hash+'.py'))
                    native.update(api='/plugin-assets/'+code_hash+'.py',ext=ext)
                else:
                    modules={}
                    engine,asset=self.module(entry['api'],directory,modules)
                    spec['modules']=[pair[0] for pair in modules.values()]
                    spec['engine']=engine
                    if rule_body is not None:
                        (directory/'rule.js').write_bytes(rule_body);spec['rule']=True
                        if not (ASSETS/(rule_hash+'.js')).exists():
                            temporary=ASSETS/(rule_hash+'.'+str(threading.get_ident())+'.tmp');temporary.write_bytes(rule_body);temporary.replace(ASSETS/(rule_hash+'.js'))
                        native['ext']='/plugin-assets/'+rule_hash+'.js'
                    elif ext:native['ext']=ext
                    native['api']='/plugin-assets/'+asset
                (directory/'spec.json').write_text(json.dumps(spec,ensure_ascii=False))
                for path in directory.iterdir():
                    if path.is_file():path.chmod(0o644)
                with socketserver.ThreadingUnixStreamServer(str(directory/'proxy.sock'),Proxy) as proxy:
                    proxy.daemon_threads=True;(directory/'proxy.sock').chmod(0o666)
                    server_thread=threading.Thread(target=lambda:proxy.serve_forever(poll_interval=.1),daemon=True)
                    server_thread.start()
                    with self.lock:self.ran+=1
                    try:
                        record=self.docker(directory,min(180,max(1,self.remaining())))
                    finally:
                        proxy.shutdown();server_thread.join(timeout=1)
                record['status']='passed' if record.get('passed') else 'failed'
                if record.get('passed'):record['site']=native
        except Exception as exc:
            reason='单站超时' if isinstance(exc,TimeoutError) else type(exc).__name__+(' · '+str(exc)[:100] if isinstance(exc,ValueError) else '')
            record=failure(reason,'timeout' if isinstance(exc,TimeoutError) else 'failed')
        finally:
            with self.lock:
                if record is not None:
                    record.update(id=content_id,name=entry['name'],runtime=runtime,checked=time.time(),
                                  elapsed=round(time.monotonic()-started,2),source_ids=entry.get('source_ids',[]),aliases=entry.get('aliases',[entry['name']]))
                    self.results[content_id]=record
                if owner:self.events[content_id].set()
                self.finished+=1
                summary=self.summary()
            with db() as conn:
                conn.execute('UPDATE jobs SET report=? WHERE id=?',(json.dumps(summary,ensure_ascii=False),self.job))
    def summary(self):
        elapsed=time.monotonic()-self.timer
        return {'候选配置去重':self.total,'完成条目':self.finished,'代码和参数再次归并':self.duplicates,
                '黑名单跳过':self.manifest.get('blocked_count',0),
                '实际启动插件执行':self.ran,'三项通过':sum(bool(r.get('passed')) for r in self.results.values()),
                '缺少运行环境':sum(r.get('status')=='unsupported' for r in self.results.values()),
                '已用秒':round(self.baseline+elapsed,1),'总预算秒':self.budget}
    def finish(self):
        entries=self.manifest['entries']
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.run_one,[entry for entry in entries if entry['runtime'] != 'JAR']))
        jars=[entry for entry in entries if entry['runtime']=='JAR']
        if jars:
            from jar_probe import run as run_jars
            def jar_progress(raw):
                report=self.summary() | {'JAR已测候选':raw.get('tested_count',0),
                    'JAR待测候选':raw.get('remaining_count',len(jars)),
                    'JAR本轮三项通过':sum(bool(row.get('passed')) for row in raw.get('records',[]))}
                with db() as conn:conn.execute('UPDATE jobs SET report=? WHERE id=?',(json.dumps(report,ensure_ascii=False),self.job))
            for record in run_jars(jars,max(0,self.remaining()),jar_progress):
                keys=record.pop('_entry_ids',[record['id']])
                for key in keys:self.aliases[key]=record['id']
                self.results[record['id']]=record
                self.finished+=len(keys)
                self.duplicates+=max(0,len(keys)-1)
                if record.get('executed'):self.ran+=1

        # Preserve all names and original source links while publishing each
        # code+parameters result once.
        for entry in entries:
            key=self.aliases.get(entry['id'],entry['id'])
            if key not in self.results:self.results[key]=failure('总预算内未完成','budget') | {'id':key,'name':entry['name'],'runtime':entry['runtime'],'checked':time.time()}
            record=self.results[key]
            record['aliases']=list(dict.fromkeys(record.get('aliases',[])+entry.get('aliases',[entry['name']])))
            record['source_ids']=list(dict.fromkeys(record.get('source_ids',[])+entry.get('source_ids',[])))
        for record in self.results.values():
            logical_keys=[key for key,value in self.aliases.items() if value==record.get('id')]
            if record.get('site') and logical_keys:
                record['site']['key']='nas-plugin-'+min(logical_keys)
        previous_review=read('plugin-review.json',{})
        previous=read('plugin-results.json',{})
        records={row['id']:row for row in previous.get('records',[]) if isinstance(row,dict) and row.get('id')}
        records.update(self.results)
        reviews=dict(previous_review.get('reviews',{}))
        for key,record in self.results.items():
            review=review_record(record)
            record['review']=review
            reviews[key]=review
        for key,review in reviews.items():
            if key in records:records[key]['review']=review
        accepted=select_accepted(reviews)
        post={key:post_check(records.get(key,{})) for key in accepted}
        for key,checked in post.items():
            if key in records:records[key]['post_check']=checked
        accepted=[key for key in accepted if post[key]['ok']]
        publish('plugin-review.json',{'checked':time.time(),'accepted':accepted,'reviews':reviews,
                                      'post_check':post,
                                      'phase':self.manifest.get('phase','full'),'max_lines':MAX_LINES,
                                      'max_seconds':MAX_SECONDS,'slow_seconds':SLOW_SECONDS,
                                      'summary':{'候选':len(reviews),'通过结果验收':sum(r['ok'] for r in reviews.values()),
                                                 '最终保留':len(accepted),
                                                 '超时剔除':sum(r['ok'] and r['seconds']>MAX_SECONDS for r in reviews.values()),
                                                 '慢速剔除':sum(r['ok'] and SLOW_SECONDS<r['seconds']<=MAX_SECONDS for r in reviews.values()) if len(accepted)>MAX_LINES else 0,
                                                 '弹窗':sum(bool(r['markers']) for r in reviews.values()),
                                                 '终检剔除':sum(not row['ok'] for row in post.values())}})
        elapsed=round(self.baseline+time.monotonic()-self.timer,1)
        report=self.summary() | {'本轮总耗时秒':elapsed,'标准阶段秒':self.baseline,
                                 '插件阶段秒':round(time.monotonic()-self.timer,1),
                                 '结果明细':'/admin/plugins','超时未完成':sum(r.get('status')=='budget' for r in self.results.values())}
        aliases=dict(previous.get('aliases',{})) | self.aliases
        history=(previous.get('durations',[])+[elapsed])[-3:]
        daily=True
        report['测活计划']='每天 07:00（用户固定计划）'
        publish('plugin-results.json',{'checked':time.time(),'durations':history,'records':list(records.values()),
                                       'aliases':aliases,'summary':report,'manifest_updated':self.manifest.get('updated')})
        with db() as conn:
            conn.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',('health_once_daily',json.dumps(daily)))
            conn.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',('health_schedule_fixed','true'))
            conn.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',('health_elapsed_seconds',json.dumps(elapsed)))
            for source_id,raw in conn.execute('SELECT source_id,report FROM source_health').fetchall():
                health=json.loads(raw);changed=False;unique={};other=[]
                for row in health.get('站点检查',[]):
                    identity=row.get('_plugin_id')
                    if not identity:other.append(row);continue
                    content=self.aliases.get(identity,identity);result=self.results.get(content)
                    if result:
                        if result.get('passed'):state='三项检查通过'
                        elif result.get('status')=='unsupported':state='待运行验证 · 需要 Android JAR 执行环境'
                        elif result.get('status')=='unverified':state='待运行验证 · Android环境异常，源未判定'
                        elif result.get('status')=='budget':state='待运行验证 · 本轮预算内未完成'
                        else:state='未通过 · '+result.get('原因',result.get('加载错误') or '五项检查未全部通过')
                        row.update(结果=state,阶段检查=result['阶段检查'],
                                   起播秒=(result.get('review') or {}).get('seconds',result.get('elapsed')));changed=True
                    if content in unique:
                        aliases=unique[content].setdefault('别名',[])
                        if row['站点'] not in aliases:aliases.append(row['站点'])
                    else:unique[content]=row
                if changed:
                    health['站点检查']=other+list(unique.values())
                    health['插件三项通过']=sum(row.get('结果')=='三项检查通过' for row in unique.values())
                    health['待运行验证插件']=sum(row.get('结果','').startswith('待运行验证') for row in unique.values())
                    if health['插件三项通过']:
                        health['结果']='标准与插件站点通过检查' if health.get('媒体抽测通过接口') else '有插件站点通过三项检查'
                        conn.execute('INSERT OR REPLACE INTO verified_sources VALUES (?,?)',(source_id,time.time()))
                    conn.execute('UPDATE source_health SET report=? WHERE source_id=?',(json.dumps(health,ensure_ascii=False),source_id))
            conn.execute('UPDATE jobs SET status=?,finished=?,report=? WHERE id=?',('done' if not report['超时未完成'] else 'failed',time.time(),json.dumps(report,ensure_ascii=False),self.job))
        return report


def review_record(record):
    reasons=[]
    elapsed=round(float(record.get('elapsed') or 0),1)
    if not record.get('passed'):reasons.append('播放/搜索/分类未全通过')
    stages=record.get('阶段检查') or {}
    allowed={'播放':('通过',),'搜索':('通过',),'分类':('通过','替代通过')}
    failed=[name for name in STAGES if not str(stages.get(name,'')).startswith(allowed.get(name,('通过','替代通过')))]
    if failed:reasons.append('阶段失败：'+'、'.join(failed))
    text=' '.join(str(record.get(key) or '') for key in ('原因','加载错误','诊断'))+' '.join(map(str,stages.values()))
    diagnostics=record.get('诊断') or {}
    errors=[str(value) for value in diagnostics.get('player_errors',[]) if str(value).strip()] if isinstance(diagnostics,dict) else []
    if errors:reasons.append('播放诊断异常')
    bad_markers=('替代通过 · HTTP可达','EmptyPlayList','JSONException','IOException: EmptyList','__host_pending__','爬虫组件加载失败','$$$http://$$$')
    if any(marker.casefold() in text.casefold() for marker in bad_markers):reasons.append('伪通过或解析异常')
    markers=sorted({word for word in POPUP_MARKERS if word.casefold() in text.casefold()})
    if markers:reasons.append('验证/弹窗：'+'、'.join(markers))
    if record.get('加载错误') and record.get('passed'):reasons.append('运行异常')
    return {'ok':not reasons,'seconds':elapsed,'reasons':reasons,'markers':markers}


def post_check(record):
    reasons=[];text=json.dumps(record.get('诊断') or {},ensure_ascii=False)
    text+=' '.join(str(record.get(key) or '') for key in ('原因','加载错误'))
    markers=sorted({word for word in POPUP_MARKERS if word.casefold() in text.casefold()})
    if markers:reasons.append('弹窗/验证：'+'、'.join(markers))
    if not record.get('passed'):reasons.append('未通过检测')
    if not record.get('site'):reasons.append('缺少可用站点配置')
    return {'ok':not reasons,'reasons':reasons,'markers':markers}


def select_accepted(reviews):
    ok=[key for key,row in reviews.items() if row.get('ok') and float(row.get('seconds') or 0)<=MAX_SECONDS]
    if len(ok)>MAX_LINES:
        ok=[key for key in ok if float(reviews[key].get('seconds') or 0)<=SLOW_SECONDS]
    return ok


def blockable(record):
    if not isinstance(record,dict) or record.get('passed'):return False
    return record.get('status') in ('failed','incompatible','timeout')


def entry_blocked(entry, blocklist=None, now=None):
    if blocklist is None:blocklist=read('plugin-blocklist.json',{'entries':[]})
    now=time.time() if now is None else now
    manual={str(value) for value in blocklist.get('manual_names',[]) if str(value).strip()}
    if manual & ({str(entry.get('name') or '')} | {str(value) for value in (entry.get('aliases') or [])}):
        return True
    return False


def update_blocklist(results, aliases=None, now=None):
    now=time.time() if now is None else now
    data=read('plugin-blocklist.json',{'entries':[]})
    entries={item['id']:item for item in data.get('entries',[]) if isinstance(item,dict) and item.get('id')}
    aliases=aliases or {}
    for record in results.values():
        if record.get('passed'):
            entries.pop(record.get('id',''),None)
            continue
        if not blockable(record):continue
        identity=record.get('id','')
        if not identity:continue
        ids={identity}
        ids |= {key for key,value in aliases.items() if value==identity}
        site=record.get('site') or {}
        if str(site.get('key','')).startswith('nas-plugin-'):
            ids.add(str(site['key'])[len('nas-plugin-'):])
        item=entries.get(identity,{'id':identity,'created':now,'retries':0})
        item.update(name=record.get('name',''),reason=str(record.get('原因') or record.get('加载错误') or '')[:240],
                    status=record.get('status',''),ids=sorted(ids),checked=record.get('checked',now),
                    blocked=now,next_retry=now+BLOCK_SECONDS,retries=int(item.get('retries',0))+1)
        item.pop('keys',None)
        entries[identity]=item
    publish('plugin-blocklist.json',{'updated':now,'manual_names':data.get('manual_names',[]),
                                     'entries':list(entries.values())})


def address_identity(entry):
    def norm(value):
        text=str(value or '').split(';',1)[0]
        try:return canonical_asset(text)
        except (ValueError,TypeError):return text
    ext=entry.get('ext')
    if not isinstance(ext,(dict,list)):ext=str(ext or '')
    return json.dumps([entry.get('runtime'),norm(entry.get('api')),ext,
                       norm(entry.get('jar')),norm(entry.get('config'))],
                      sort_keys=True,ensure_ascii=False)


def dedupe_by_address(entries):
    merged={}
    for entry in entries:
        key=address_identity(entry)
        if key not in merged:
            merged[key]=dict(entry)
            continue
        old=merged[key]
        old['source_ids']=list(dict.fromkeys(old.get('source_ids',[])+entry.get('source_ids',[])))
        old['aliases']=list(dict.fromkeys(old.get('aliases',[])+[entry.get('name','')]))
    return list(merged.values())


def job_manifest(manifest, query):
    # A manual plugin-only run must not pay for an old standard scan again.
    try:
        metadata=json.loads(query) if query else {}
        spent=max(0,min(18000,float(metadata.get('standard_seconds',0))))
    except (ValueError,TypeError,AttributeError):spent=0
    return manifest | {'standard_seconds':spent}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--pending',action='store_true');parser.add_argument('--budget',type=int,default=18000)
    args=parser.parse_args()
    lock=open(DATA/'plugin-scan.lock','w')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:return
    with db() as conn:
        # A previous host process died; rerun that job from its manifest.
        conn.execute("UPDATE jobs SET status='queued' WHERE kind='plugin_scan' AND status='running'")
        row=conn.execute("SELECT id,query FROM jobs WHERE kind='plugin_scan' AND status='queued' ORDER BY id LIMIT 1").fetchone()
        if not row:return
        job=row[0];conn.execute("UPDATE jobs SET status='running',started=? WHERE id=?",(time.time(),job))
        enabled={r[0] for r in conn.execute('SELECT id FROM sources WHERE enabled=1')}
    manifest=job_manifest(read('plugin-candidates.json',{'entries':[]}),row[1])
    try:only_ids=set(json.loads(row[1] or '{}').get('entry_ids') or [])
    except (ValueError,TypeError,AttributeError):only_ids=set()
    candidates=[e for e in manifest['entries'] if set(e.get('source_ids',[])) & enabled and (not only_ids or e.get('id') in only_ids)]
    blocklist=read('plugin-blocklist.json',{'entries':[]})
    candidates=[e for e in candidates if not entry_blocked(e,blocklist)]
    candidates=dedupe_by_address(candidates)
    review=read('plugin-review.json',{})
    tested=set(review.get('reviews',{}))
    tested |= {row['id'] for row in read('plugin-results.json',{}).get('records',[]) if isinstance(row,dict) and row.get('id')}
    known=[e for e in candidates if e.get('id') in tested]
    fresh=[e for e in candidates if e.get('id') not in tested]
    budget=min(18000,max(1,args.budget));started=time.monotonic();spent=float(manifest.get('standard_seconds') or 0)
    report={}
    try:
        for phase,entries in (('known',known),('fresh',fresh)):
            if not entries:continue
            remaining=max(1,budget-round(time.monotonic()-started,1))
            phase_manifest=manifest | {'entries':entries,'phase':phase,'standard_seconds':spent,
                                       'blocked_count':len(candidates)-len(entries)}
            report=Scan(job,phase_manifest,remaining).finish()
            spent+=round(time.monotonic()-started,1)-spent
        report['已测优先']=len(known);report['新增与未测']=len(fresh);report['地址去重后']=len(candidates)
        print(json.dumps(report,ensure_ascii=False),flush=True)
    except Exception as exc:
        with db() as conn:conn.execute("UPDATE jobs SET status='failed',finished=?,report=? WHERE id=?",(time.time(),json.dumps({'错误':type(exc).__name__}),job))
        raise
if __name__=='__main__':main()
