"""On-demand headless Android sandbox; no upstream VNC/supervisor startup scripts."""
import argparse,os,subprocess,time,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
NAME='iptv-android-probe'
# Exact config ID verified from the pinned upstream manifest during offline transfer.
# Upstream manifest: sha256:5d9472c1a778cd01651140d543001edecb3ca5b8cc549fac1bdee4ef2eefb4bc
IMAGE='sha256:cc019534300e190b9743086859403290bac0e34b855bf7a95119d526cbbf3637'
def docker(*args,check=True):
    return subprocess.run(['docker',*args],capture_output=True,text=True,check=check,timeout=45)
def start():
    path=ROOT/'data/android-probe-proxy';path.mkdir(exist_ok=True)
    found=docker('inspect',NAME,check=False)
    if found.returncode == 0:
        try:
            state=docker('exec',NAME,'adb','shell','getprop','sys.boot_completed',check=False)
            if state.stdout.strip()=='1':return
        except subprocess.TimeoutExpired:
            pass
        # Recreate an unresponsive VM instead of starting a second QEMU on its locked AVD.
        docker('rm','-f',NAME)
        found=docker('inspect',NAME,check=False)
    available = next(int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))
    if available < 3 * 1024 * 1024:
        raise RuntimeError('Android JAR pilot requires at least 3 GiB available host memory; production services are kept running')
    if found.returncode:
        docker('run','-d','--name',NAME,'--entrypoint','sleep','--network','none','--cap-drop','ALL',
               '--security-opt','no-new-privileges','--device','/dev/kvm',
               '--group-add',str(os.stat('/dev/kvm').st_gid),'--memory','3g','--memory-swap','3g',
               '--cpus','1.5','--pids-limit','512','--label','com.moyo.nas-iptv.project=nas-iptv',
               '-v',str(path)+':/proxy:ro',IMAGE,'infinity')
    else:
        docker('start',NAME)
    docker('exec',NAME,'sh','-c','test -f "$HOME/.android/avd/nas-iptv.ini" || echo no | avdmanager create avd -f -n nas-iptv -k "system-images;android-30;google_apis;x86_64" -d pixel')
    docker('exec','-d',NAME,'sh','-c','/opt/android/emulator/emulator @nas-iptv -memory 1024 -lowram -cores 2 -no-window -no-audio -no-boot-anim -skin 640x360 -gpu off -feature -Vulkan -no-snapshot >/tmp/nas-emulator.log 2>&1')
    deadline=time.monotonic()+300
    while time.monotonic()<deadline:
        state=docker('exec',NAME,'adb','shell','getprop','sys.boot_completed',check=False)
        if state.stdout.strip()=='1':return
        time.sleep(2)
    docker('stop','-t','10',NAME,check=False)
    raise RuntimeError('Android boot timeout; sandbox stopped')
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['start','stop']);args=parser.parse_args()
    if args.action=='stop':docker('stop','-t','10',NAME,check=False)
    else:
        try:start()
        except Exception:
            docker('stop','-t','10',NAME,check=False)
            raise
