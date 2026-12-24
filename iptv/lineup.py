import json
import re
import time

from .core import key_name
from .quality import quality_key
from .store import channel_filters, live_keywords, publish, read, save_channel_filters, settings


def row_key(row):
    return row.get('key') or key_name(row['name'])


def candidate_rows(catalog):
    return read('live-candidates.json', catalog.get('live', []))


def chinese_channel(row):
    name = row.get('name', '')
    if re.search(r'^(?:CCTV|CGTN|CETV|CNTV|TVB|RTHK|HOY|VIUTV)|凤凰|鳳凰', name, re.I):
        return True
    source_groups = ' '.join(line.get('group', '') for line in row.get('lines', []))
    foreign = r'美国|美國|英国|英國|日本|韩国|韓國|俄罗斯|俄羅斯|法国|法國|新加坡|马来|泰国|印度|欧洲|歐洲|欧美|歐美|海外|国际|國際|(?<![A-Za-z0-9])(?:CNN|BBC|FOX|NHK|KBS|SBS|MBC|NBC|CBS|ABC|ESPN|HBO|CNBC|DISCOVERY|NATGEO|FRANCE|SKY|EUROSPORT|DW|RT|TV5|RTL|RAI|TVE|BLOOMBERG|FRANCE24)(?![A-Za-z0-9])'
    if re.search(foreign, name, re.I):
        return False
    if re.search(r'央视|央視|卫视|衛視|中央|香港|澳门|澳門|台湾|臺灣', name):
        return True
    if re.search(foreign, source_groups, re.I):
        return False
    return bool(re.search(r'[\u3400-\u9fff]', name))


def channel_sort_key(row):
    name = row.get('name', '')
    family = 0 if re.match(r'CCTV[- ]?\d', name, re.I) else 1 if re.match(r'CGTN', name, re.I) else 2 if re.match(r'CCTV', name, re.I) else 3
    natural = tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                    for part in re.split(r'(\d+)', name))
    return (not chinese_channel(row), family, natural)


def filtered_keys(filters=None):
    filters = filters if filters is not None else channel_filters()
    return {entry.get('key') for entry in filters.get('channels', []) if entry.get('key')}


def channel_blocked(row, config=None, filters=None):
    if config is not None and any(word.casefold() in ' '.join(
            [row.get('name', ''), row.get('group', '')] +
            [line.get('title', '') for line in row.get('lines', [])] +
            [line.get('group', '') for line in row.get('lines', [])]).casefold()
            for word in live_keywords(config) if word):
        return True
    return row_key(row) in filtered_keys(filters)


def healthy_rows(rows, config=None, filters=None):
    from .review import blocked
    output = []
    for row in rows:
        if config is not None and channel_blocked(row, config, filters):
            continue
        lines = [line for line in row.get('lines', []) if not line.get('failures', 0) and not blocked(line['url'])]
        if lines:
            output.append(row | {'lines': lines})
    return output


def add_channel_filters(keys, by_key):
    filters = channel_filters()
    entries = {entry.get('key'): entry for entry in filters.get('channels', []) if entry.get('key')}
    changed = False
    for key in keys:
        row = by_key.get(key)
        if row and key not in entries:
            entries[key] = {'key': key, 'name': row.get('name', key), 'created': time.time()}
            changed = True
    if changed:
        filters['channels'] = list(entries.values())
        save_channel_filters(filters)
    return changed


def remove_channel_filters(keys):
    filters = channel_filters()
    remaining = [entry for entry in filters.get('channels', []) if entry.get('key') not in set(keys)]
    if len(remaining) != len(filters.get('channels', [])):
        save_channel_filters({'channels': remaining})
        return True
    return False


def choose_lineup(rows, config, preference, filters=None):
    rows = healthy_rows(rows, config, filters)
    rows.sort(key=channel_sort_key)
    by_key = {row_key(row): row for row in rows}
    selected = set(preference.get('selected', []))
    excluded = set(preference.get('excluded', [])) | filtered_keys(filters)
    groups = preference.get('groups', {}) if isinstance(preference.get('groups', {}), dict) else {}
    candidates = [key for key in selected if key in by_key and key not in excluded]
    if preference.get('manual_order'):
        order_index = {key: index for index, key in enumerate(preference.get('order', []))}
        chosen = sorted(candidates, key=lambda key: order_index.get(key, len(order_index)))
    else:
        chosen = sorted(candidates, key=lambda key: channel_sort_key(by_key[key]))
    output, size = [], 0
    for key in chosen:
        row = by_key[key]
        words = live_keywords(config)
        max_height = int(config.get('live_max_height', 1080))
        lines = [line for line in row['lines']
                 if int(line.get('height') or 0) <= max_height
                 and not any(word.casefold() in ' '.join((row['name'], row['group'], line.get('title', ''),
                                                         line.get('group', ''))).casefold() for word in words)]
        # First choose the best line, then independent hosts, then same-host reserves.
        from urllib.parse import urlsplit
        ranked = sorted(lines, key=quality_key)
        independent, reserve, risky, hosts = [], [], [], set()
        for line in ranked:
            if quality_key(line)[1]:
                risky.append(line)
                continue
            host = urlsplit(line['url']).hostname
            (reserve if host in hosts else independent).append(line)
            hosts.add(host)
        lines = (independent + reserve + risky)[:config['line_limit']]
        if not lines:
            continue
        row_size = len(row['name'].encode()) + sum(len(line['url'].encode()) + 32 for line in lines) + 90
        if size + row_size > config['byte_limit']:
            continue
        group = groups.get(key, row.get('group', ''))
        output.append(row | {'lines': lines, 'group': group})
        size += row_size
        if len(output) >= config['channel_limit']:
            break
    return output


def publish_live(query):
    preference = json.loads(query)
    catalog = read('catalog.json', {'live': [], 'vod': []})
    candidates = read('live-candidates.json', None)
    if candidates is None:
        candidates = catalog['live']
        publish('live-candidates.json', candidates)
    rows = choose_lineup(candidates, settings(), preference, channel_filters())
    if not rows:
        return {'结果': '选中的频道当前无可发布线路，保留上次发布'}
    selected = set(preference.get('selected', []))
    groups = preference.get('groups', {}) if isinstance(preference.get('groups', {}), dict) else {}
    included = sum(row_key(row) in selected for row in rows)
    publish('catalog.json', catalog | {'live': rows, 'live_preference': preference, 'published': time.time()})
    return {'频道': len(rows), '已勾选频道发布': included,
            '手动分组': sum(row_key(row) in groups for row in rows),
            '排除频道': len(preference.get('excluded', []))}
