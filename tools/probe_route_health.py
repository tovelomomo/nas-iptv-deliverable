import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('IPTV_DATA', str(ROOT / 'data'))

from iptv.store import read
from iptv.worker import measure_vod_item


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--per-source', type=int, default=4)
    args = parser.parse_args()
    catalog = read('catalog.json', {})
    rows = []
    for base, sections in catalog.get('vod_sections', {}).items():
        seen = set()
        for section, result in sections.items():
            for row in result.get('list', [])[:args.per_source]:
                if not isinstance(row, dict) or not row.get('vod_play_url'):
                    continue
                key = str(row.get('vod_id') or row.get('vod_name') or '')
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(measure_vod_item, rows))
    passed = [entry for entry in results if entry]
    print(json.dumps({'probed': len(rows), 'passed': len(passed),
                      'seconds': round(time.monotonic() % 1, 2)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
