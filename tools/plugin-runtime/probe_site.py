"""Plugin lifecycle test executed inside a disposable container."""
import importlib.util,json,os,re,socket,socketserver,subprocess,sys,threading,tempfile
from urllib.parse import urlsplit,urljoin
import requests
from Crypto.Cipher import AES
sys.path.insert(0,'/input/runtime')
from network_proxy import Bridge

stages={}
def checked(name,callback,valid):
    try:
        value=callback()
        if isinstance(value,str):value=json.loads(value)
        if not valid(value):raise ValueError('EmptyOrInvalidResult')
        stages[name]='通过';return value
    except Exception as exc:
        stages[name]='失败 · '+type(exc).__name__;raise

def media_bytes(url,headers):
    headers=dict(headers or {})
    headers.pop('Range',None)
    def fetch(target,media=False):
        h=headers | ({'Range':'bytes=0-3999999'} if media else {})
        with requests.get(target,headers=h,stream=True,timeout=(4,12)) as r:
            r.raise_for_status();body=bytearray()
            for part in r.iter_content(65536):
                body.extend(part)
                if len(body)>=4_000_000:break
            return r.url,bytes(body)
    current,body=fetch(url,True)
    for _ in range(4):
        if not body.lstrip(b'\xef\xbb\xbf\r\n ').startswith(b'#EXTM3U'):return body
        text=body.decode('utf-8-sig','replace');refs=[s.strip() for s in text.splitlines() if s.strip() and not s.startswith('#')]
        if not refs:raise ValueError('EmptyHLS')
        if '#EXT-X-STREAM-INF:' in text:
            current,body=fetch(urljoin(current,refs[0]));continue
        parent=current;index=min(1,len(refs)-1);current,body=fetch(urljoin(parent,refs[index]),True)
        keys=[];position=0
        for line in text.splitlines():
            if line.startswith('#EXT-X-KEY:'):keys=[line.partition(':')[2]]
            elif line.strip() and not line.startswith('#'):
                if position==index:break
                position+=1
        if keys and 'METHOD=AES-128' in keys[-1]:
            uri=re.search(r'URI="([^"]+)"',keys[-1]);iv=re.search(r'IV=0x([0-9a-fA-F]+)',keys[-1])
            if not uri:raise ValueError('MissingHLSKey')
            _,key=fetch(urljoin(parent,uri[1]));seq=re.search(r'#EXT-X-MEDIA-SEQUENCE:(\d+)',text)
            nonce=bytes.fromhex(iv[1].zfill(32)) if iv else (int(seq[1]) + index if seq else index).to_bytes(16,'big')
            body=AES.new(key,AES.MODE_CBC,nonce).decrypt(body)
        init=re.search(r'#EXT-X-MAP:.*?URI="([^"]+)"',text)
        if init:
            _,initial=fetch(urljoin(parent,init[1]));body=initial+body
        return body
    raise ValueError('TooManyHLSLevels')

def decode_media(entry):
    if entry.get('error'):return {'通过':False,'原因':entry['error'][:140]}
    try:
        headers=entry.get('headers') or {}
        if isinstance(headers,str):headers=json.loads(headers)
        body=media_bytes(entry['url'],headers)
        frame=subprocess.run(['ffmpeg','-v','error','-threads','1','-filter_threads','1',
            '-protocol_whitelist','pipe','-i','pipe:0','-an','-frames:v','1','-vf','scale=16:16',
            '-pix_fmt','gray','-f','rawvideo','pipe:1'],input=body,capture_output=True,timeout=8)
        passed=len(frame.stdout)>=256
        if not passed and body[4:8] == b'ftyp':
            # MP4 metadata may be at the end. Preserve the original offsets in
            # a sparse, seekable file; download only the head and tail.
            probe_headers=dict(headers or {}) | {'Range':'bytes=0-0'}
            with requests.get(entry['url'],headers=probe_headers,stream=True,timeout=(4,10)) as r:
                r.raise_for_status()
                length=re.search(r'/(\d+)$',r.headers.get('Content-Range',''))
                total=int(length[1]) if length else int(r.headers.get('Content-Length') or 0)
            if len(body)<total<=16_000_000_000:
                start=max(len(body),total-1_000_000)
                with requests.get(entry['url'],headers=dict(headers or {}) | {'Range':f'bytes={start}-{total-1}'},
                                  stream=True,timeout=(4,12)) as r:
                    r.raise_for_status()
                    if r.status_code!=206:raise ValueError('MP4TailRangeUnsupported')
                    tail=r.raw.read(1_000_001,decode_content=True)
                    if len(tail)>1_000_000:raise ValueError('MP4TailTooLarge')
                with tempfile.NamedTemporaryFile(suffix='.mp4') as sample:
                    sample.write(body);sample.seek(start);sample.write(tail);sample.truncate(total);sample.flush()
                    frame=subprocess.run(['ffmpeg','-v','error','-threads','1','-filter_threads','1',
                        '-protocol_whitelist','file,pipe','-i',sample.name,'-an','-frames:v','1','-vf','scale=16:16',
                        '-pix_fmt','gray','-f','rawvideo','pipe:1'],capture_output=True,timeout=8)
                    passed=len(frame.stdout)>=256
        return {'通过':passed,'节目':str(entry.get('title') or '')[:100],'字节':len(body),'原因':'' if passed else '视频帧解码失败'}
    except Exception as exc:
        code=getattr(getattr(exc,'response',None),'status_code',None)
        return {'通过':False,'原因':type(exc).__name__+(' HTTP '+str(code) if code else '')}

def main():
    service=socketserver.ThreadingTCPServer(('127.0.0.1',0),Bridge);service.daemon_threads=True
    threading.Thread(target=service.serve_forever,daemon=True).start()
    os.environ['PUBLIC_PROXY_PORT']=str(service.server_address[1])
    original=requests.sessions.Session.request
    def request(session,method,url,**kwargs):
        if urlsplit(url).hostname not in ('127.0.0.1','localhost','::1'):
            proxy='http://127.0.0.1:'+os.environ['PUBLIC_PROXY_PORT'];kwargs['proxies']={'http':proxy,'https':proxy}
        kwargs.setdefault('timeout',(4,10))
        return original(session,method,url,**kwargs)
    requests.sessions.Session.request=request
    spec=json.load(open('/input/spec.json'));media=[];error=''
    try:
        if spec['runtime']=='JS':
            process=subprocess.run(['node','--max-old-space-size=160','/input/runtime/host.mjs'],capture_output=True,text=True,timeout=140)
            result=json.loads(process.stdout.strip().splitlines()[-1]);stages.update(result.get('stages',{}));media=result.get('media',[]);error=result.get('error','')
        else:
            loader=importlib.util.spec_from_file_location('nas_plugin','/input/plugin.py');module=importlib.util.module_from_spec(loader);loader.loader.exec_module(module)
            spider=module.Spider();ext=spec.get('ext') or '';spider.init(json.dumps(ext,ensure_ascii=False) if isinstance(ext,(dict,list)) else ext)
            title=''
            for keyword in str(spec.get('probe_titles') or '电影,电视剧,短剧').split(','):
                try:
                    found=spider.searchContent(keyword.strip(),False)
                    if isinstance(found,str):found=json.loads(found)
                    if found and found.get('list'):
                        listing=found['list'];title=keyword.strip();break
                except Exception:pass
            else:raise ValueError('SearchEmpty')
            stages['搜索']='通过';spec['search_mode']=True
            for item in listing[:2]:
                try:
                    detail=spider.detailContent([str(item['vod_id'])])
                    if isinstance(detail,str):detail=json.loads(detail)
                    film=detail['list'][0]
                    if not film.get('vod_play_url'):raise ValueError('EmptyPlayList')
                    flag=str(film.get('vod_play_from') or '').split('$$$')[0];episode=film['vod_play_url'].split('$$$')[0].split('#')[0]
                    played=spider.playerContent(flag,episode.split('$',1)[-1],[])
                    if isinstance(played,str):played=json.loads(played)
                    if str(played.get('parse',0))=='1':raise ValueError('SniffingRequired')
                    media.append({'url':played['url'],'headers':played.get('header') or {},'title':item.get('vod_name')})
                except Exception as exc:media.append({'error':type(exc).__name__})
            if not any(row.get('url') for row in media):raise ValueError('NoPlayableUrl')
            try:
                home=spider.homeContent(False)
                cls=[v for v in (home or {}).get('class',[]) if not re.search('直播|儿童|少儿|歌曲|音乐|网盘|小说|课堂|相声|伦理',v.get('type_name',''))]
                if not cls:raise ValueError('EmptyClass')
                category=spider.categoryContent(str(cls[0]['type_id']),'1',False,{})
                if not (category or {}).get('list'):raise ValueError('EmptyList')
                stages['分类']='通过'
            except Exception:
                stages['分类']='替代通过 · 搜索结果';spec['category_mode']='search_result'
    except Exception as exc:error=type(exc).__name__
    records=[decode_media(entry) for entry in media]
    passed=any(row['通过'] for row in records)
    stages['播放']='通过 · 视频帧解码' if passed else '失败 · 无可解码视频'
    complete={name:stages.get(name,'未执行 · 前置环节未通过') for name in ('播放','搜索','分类')}
    sys.stdout.write(json.dumps({'passed':all(value.startswith(('通过','替代通过')) for value in complete.values()),'阶段检查':complete,
        '播放检查记录':records,'加载错误':error[:160]},ensure_ascii=False)+'\n')
if __name__=='__main__':main()
