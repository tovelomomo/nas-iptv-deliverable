"""Remove only this project's obsolete assets and unused images. Dry-run by default."""
import argparse,json,re,shutil,sqlite3,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent

def docker(*args):
 return subprocess.run(['docker',*args],capture_output=True,text=True,check=True).stdout

def plan():
 if 'name: nas-iptv' not in (ROOT/'compose.yaml').read_text():raise RuntimeError('项目目录不匹配')
 current={v['Id'] for v in json.loads(docker('image','inspect','nas-iptv:local','iptv-plugin-probe:local'))}
 container_ids=docker('ps','-aq').split()
 used={v['Image'] for v in json.loads(docker('inspect',*container_ids))} if container_ids else set()
 images=[]
 for image_id in dict.fromkeys(docker('image','ls','-aq','--no-trunc').split()):
  if image_id in current or image_id in used:continue
  detail=json.loads(docker('image','inspect',image_id))[0]
  tags=detail.get('RepoTags') or []
  if tags and not all(tag.startswith(('nas-iptv:','iptv-plugin-probe:','iptv-python-probe:')) for tag in tags):continue
  labels=detail.get('Config',{}).get('Labels') or {}
  history=docker('history','--no-trunc','--format','{{.CreatedBy}}',image_id)
  owned=labels.get('com.moyo.nas-iptv.project')=='nas-iptv' or ('COPY iptv iptv' in history and 'IPTV_DATA=/data' in history)
  if owned:images.append((detail.get('Created',''),image_id,tags))
 # Only assets reachable from current verified sites are necessary to serve TV clients.
 registry=ROOT/'data/published/plugin-results.json'
 results=json.loads(registry.read_text()) if registry.exists() else {}
 assets=ROOT/'data/published/plugin-assets';keep=set();pending=[]
 for row in results.get('records',[]):
  if row.get('passed'):
   for field in ('api','ext','jar'):
    value=row.get('site',{}).get(field)
    if isinstance(value,str) and re.fullmatch(r'/plugin-assets/[0-9a-f]{64}\.(?:js|py|jar)',value):pending.append(value.rsplit('/',1)[-1])
 while pending:
  name=pending.pop()
  if name in keep:continue
  keep.add(name);path=assets/name
  if path.exists():
   pending.extend(re.findall(r'[\'"](?:\./|/plugin-assets/)([0-9a-f]{64}\.(?:js|py|jar))[\'"]',path.read_text(errors='replace')))
 files=[path for path in assets.iterdir() if path.is_file() and path.name not in keep] if assets.exists() else []
 cache=ROOT/'data/plugin-cache'
 if cache.exists():files.extend(path for path in cache.iterdir() if path.is_file())
 for name in ('tools/selftest.mp4','data/published/live-pool-seed.json'):
  path=ROOT/name
  if path.exists():files.append(path)
 for directory in [ROOT,ROOT/'iptv',ROOT/'tools',ROOT/'tests']:
  paths=directory.glob('._*') if directory==ROOT else directory.rglob('._*')
  for path in paths:
   if path.is_file() and path.read_bytes()[:4]==bytes.fromhex('00051607'):files.append(path)
 old=ROOT/'.plugin-probe'
 return {'images':sorted(images,reverse=True),'files':files,'old_folder':old if old.exists() else None,'keep_assets':len(keep),'current_images':current,'used_images':used}

def main():
 parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');args=parser.parse_args()
 result=plan()
 if args.apply:
  with sqlite3.connect(ROOT/'data/iptv.db') as conn:
   if conn.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running') AND kind!='sports'").fetchone()[0]:
    raise RuntimeError('项目任务尚未结束，暂不清理')
  cron=subprocess.run(['crontab','-l'],capture_output=True,text=True).stdout
  if str(ROOT/'tools/run-plugin-queue.sh') not in cron:raise RuntimeError('先安装最终目录的队列任务')
  for path in result['files']:path.unlink(missing_ok=True)
  if result['old_folder']:shutil.rmtree(result['old_folder'])
 removed=[];retained=[]
 for created,image_id,tags in result['images']:
  if args.apply:
   operation=subprocess.run(['docker','image','rm','--no-prune',*(tags or [image_id])],capture_output=True,text=True)
   (removed if operation.returncode==0 else retained).append(image_id)
 summary={'执行清理':args.apply,'可清理项目旧镜像':len(result['images']),'已删除镜像':len(removed),'仍被依赖':len(retained),
          '清理文件数':len(result['files']),'旧临时目录':bool(result['old_folder']),'保留已验证资源':result['keep_assets'],
          '保留最终项目镜像':len(result['current_images'])}
 print(json.dumps(summary,ensure_ascii=False))
 if retained:print(json.dumps({'保留镜像ID':retained}))
if __name__=='__main__':main()
