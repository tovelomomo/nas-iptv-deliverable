import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('IPTV_DATA', str(ROOT / 'data'))

from iptv.core import URL_PATTERN, probe
from iptv.store import publish, read
from iptv.worker import select_featured
from urllib.parse import urlsplit


def verify(row):
    links = URL_PATTERN.findall(str(row.get('vod_play_url') or '').replace('#', ' ').replace('$', ' '))
    links.sort(key=lambda url: not urlsplit(url).path.lower().endswith(('.m3u8', '.mp4', '.flv')))
    for link in dict.fromkeys(links[:2]):
        try:
            probe(link, fingerprint=False, decode=True)
            return True
        except Exception:
            continue
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', default='')
    args = parser.parse_args()
    catalog = read('catalog.json', {})
    if not catalog.get('vod_sections'):
        raise SystemExit('catalog.json 没有 vod_sections')
    featured, counts = select_featured(catalog['vod_sections'], verifier=verify)
    catalog['vod_featured'] = {base: rows for base, rows in featured.items() if rows}
    catalog['featured_rebuilt'] = time.time()
    path = Path(args.out or str(Path(os.getenv('IPTV_DATA', ROOT / 'data')) / 'published/catalog.json'))
    temporary = path.with_suffix('.featured.tmp')
    temporary.write_text(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temporary.replace(path)
    print(json.dumps({'sections': counts, 'sources': len(catalog['vod_featured']),
                      'items': sum(len(rows) for rows in catalog['vod_featured'].values()), 'path': str(path)},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
