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
    base = (os.getenv('PUBLIC_BASE_URL', '').strip() or
            os.getenv('LOCAL_BASE_URL', 'http://127.0.0.1:18881').strip()).rstrip('/')
    os.environ['PUBLIC_BASE_URL'] = base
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
        '本地订阅文件。PUBLIC_BASE_URL 未配置时由 tools/export_local.py 生成。\n'
        f'文件内地址基准：{base}\n', encoding='utf-8')
    if out.exists():
        shutil.rmtree(out)
    temp.replace(out)
    print(json.dumps({'output': str(out), 'base': base, 'files': written}, ensure_ascii=False))


if __name__ == '__main__':
    main()
