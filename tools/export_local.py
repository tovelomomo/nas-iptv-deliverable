import argparse
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('IPTV_DATA', str(ROOT / 'data'))
os.environ.setdefault('IPTV_ROLE', 'public')

ENDPOINTS = {
    'tvbox.json': '/tvbox.json',
    'yingshicang.json': '/yingshicang.json',
    'yingshicang-vod.json': '/yingshicang-vod.json',
    'live.txt': '/live.txt',
    'live.m3u': '/live.m3u',
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', default=os.getenv('LOCAL_EXPORT_DIR', str(ROOT / 'dist' / 'local')))
    args = parser.parse_args()
    local = os.getenv('LOCAL_BASE_URL', '').strip().rstrip('/') or 'http://192.168.9.8:18881'
    public = os.getenv('PUBLIC_BASE_URL', '').strip().rstrip('/')
    os.environ['LOCAL_BASE_URL'] = local
    if public:
        os.environ['PUBLIC_BASE_URL'] = public
    else:
        os.environ.pop('PUBLIC_BASE_URL', None)
    from iptv.web import app

    out = Path(args.out)
    temp = out.with_name(out.name + '.tmp')
    if temp.exists():
        shutil.rmtree(temp)
    temp.mkdir(parents=True, exist_ok=True)
    client = app.test_client()
    written = {}
    for filename, path in ENDPOINTS.items():
        response = client.get(path)
        if response.status_code != 200:
            raise SystemExit(f'{path}: HTTP {response.status_code}')
        target = temp / filename
        target.write_bytes(response.data)
        written[filename] = len(response.data)
    temp.joinpath('README.txt').write_text(
        '本地订阅文件。默认生成本地地址；配置 PUBLIC_BASE_URL 后同时包含在线源。\n'
        f'本地地址基准：{local}\n'
        f'公网地址基准：{public or "未配置"}\n', encoding='utf-8')
    if out.exists():
        shutil.rmtree(out)
    temp.replace(out)
    print(json.dumps({'output': str(out), 'local': local, 'public': public, 'files': written}, ensure_ascii=False))


if __name__ == '__main__':
    main()
