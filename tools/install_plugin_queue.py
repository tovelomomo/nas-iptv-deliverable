"""Install the NAS user's idempotent queue consumer cron entry."""
import argparse,subprocess
from pathlib import Path
parser=argparse.ArgumentParser();parser.add_argument('--install',action='store_true');args=parser.parse_args()
root=Path(__file__).resolve().parent.parent
if 'name: nas-iptv' not in (root/'compose.yaml').read_text():raise SystemExit('项目目录不匹配')
script=root/'tools/run-plugin-queue.sh';script.chmod(0o700)
entry=f'* * * * * {script} >/dev/null 2>&1 # nas-iptv-plugin-pool'
if args.install:
 current=subprocess.run(['crontab','-l'],capture_output=True,text=True)
 lines=[line for line in current.stdout.splitlines() if not line.endswith(('# nas-iptv-plugin-pool','# nas-iptv-hongguo'))]
 subprocess.run(['crontab','-'],input='\n'.join(lines+[entry])+'\n',text=True,check=True)
print(entry)
