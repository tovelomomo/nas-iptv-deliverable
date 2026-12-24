"""Build health listings for passed sources and aggregated config sources."""
from collections import defaultdict
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Shanghai')
STAGES = ('首页', '分类', '搜索', '详情', '播放')


def norm(text):
    import unicodedata
    return ''.join(ch for ch in unicodedata.normalize('NFKC', str(text or '')).casefold() if ch.isalnum())


def host(url):
    return urlsplit(str(url or '')).hostname or ''


def stamp(ts):
    if not isinstance(ts, (int, float)) or not ts:
        return ''
    return datetime.fromtimestamp(ts, TZ).strftime('%m-%d %H:%M')


def state_of(result):
    text = str(result or '')
    if text == '已屏蔽':
        return 'blocked'
    if text in ('五项检查通过', '三项检查通过'):
        return 'passed'
    if text.startswith('已过滤'):
        return 'filtered'
    if text.startswith('待运行'):
        return 'pending'
    if text.startswith('待逐站') or text == '未执行检查':
        return 'untested'
    return 'failed'


def latency_of(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if number > 0 else None


def url_key(url):
    return str(url or '').strip().rstrip('/').casefold()


def _aggregate(agg_id, url, kind, entries, checked=''):
    counts = defaultdict(int)
    rates = []
    detail = []
    for entry in entries:
        state = entry['state']
        counts[state] += 1
        if state == 'passed' and entry['latency'] is not None:
            rates.append(entry['latency'])
        detail.append(entry)
    return {
        'id': agg_id,
        'url': str(url or ''),
        'label': str(url or f"来源 #{agg_id}"),
        'kind': kind,
        'total': len(detail),
        'passed': counts['passed'],
        'failed': counts['failed'],
        'filtered': counts['filtered'],
        'pending': counts['pending'],
        'untested': counts['untested'],
        'blocked': counts['blocked'],
        'rate': round(sum(rates) / len(rates), 2) if rates else None,
        'checked': checked,
        'entries': detail,
    }


def build_report(catalog, plugin_doc=None, source_rows=None, blocklist=None):
    """Return (passed_rows, aggregate_rows, summary, agg_map)."""
    catalog = catalog or {}
    plugin_doc = plugin_doc or {}
    source_rows = source_rows or []
    blocklist = blocklist or {}
    raw_urls = blocklist.get('urls') or []
    blocked_urls = {url_key(key if isinstance(raw_urls, dict) else key) for key in raw_urls}
    blocked_names = {norm(name) for name in (blocklist.get('manual_names') or [])}
    health = catalog.get('vod_health') or {}
    published = set(catalog.get('vod') or [])

    api_names = defaultdict(set)
    api_warehouses = defaultdict(set)
    for warehouse in catalog.get('vod_warehouses') or []:
        wurl = str(warehouse.get('id') or '')
        wname = warehouse.get('name') or host(wurl)
        for site in warehouse.get('sites') or []:
            if not isinstance(site, dict):
                continue
            api = str(site.get('api') or '').strip()
            if api:
                api_names[url_key(api)].add(str(site.get('name') or host(api)))
                api_warehouses[url_key(api)].add(wurl)

    records = {}
    for row in plugin_doc.get('records') or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get('id') or row.get('name') or '')
        old = records.get(key)
        if old is None or float(row.get('checked') or 0) >= float(old.get('checked') or 0):
            records[key] = row
    plugin_by_id = {str(row.get('id')): row for row in records.values() if row.get('id')}
    plugin_by_name = {}
    for row in records.values():
        for alias in [row.get('name')] + list(row.get('aliases') or []):
            if alias:
                plugin_by_name.setdefault(norm(alias), row)

    def entry_state(entry, api):
        state = state_of(entry.get('结果'))
        if (api and url_key(api) in blocked_urls) or norm(entry.get('站点')) in blocked_names:
            return 'blocked'
        return state

    def entry_latency(entry, api, record):
        latency = latency_of(entry.get('起播秒'))
        if latency is None and api:
            stats = health.get(api.rstrip('/')) or health.get(api) or {}
            latency = latency_of(stats.get('平均起播探测秒'))
        if latency is None and record:
            latency = (latency_of((record.get('review') or {}).get('seconds'))
                       or latency_of(record.get('elapsed')))
        return latency

    def fake_pass(stages, reason=''):
        text = ' '.join(str(value) for value in (stages or {}).values()) + ' ' + str(reason or '')
        return ('替代通过' in text or 'EmptyPlayList' in text or 'JSONException' in text
                or '__host_pending__' in text)

    def make_entry(entry):
        api = entry.get('接口') or entry.get('_api')
        plugin_id = entry.get('_plugin_id')
        record = plugin_by_id.get(str(plugin_id)) if plugin_id else None
        if record is None:
            record = plugin_by_name.get(norm(entry.get('站点')))
        api_text = str(api or (record or {}).get('name') or '')
        stages = entry.get('阶段检查') or (record or {}).get('阶段检查') or {}
        state = entry_state(entry, api)
        result = str(entry.get('结果') or '')
        reason = str((record or {}).get('原因') or '')
        if state == 'passed' and fake_pass(stages, reason):
            state, result = 'failed', '未通过 · 替代通过或解析异常（不发布）'
        return {
            'name': str(entry.get('站点') or ''),
            'api': api_text,
            'api_key': url_key(api) if api else '',
            'type': str(entry.get('类型') or 'CMS'),
            'state': state,
            'result': result,
            'stages': stages,
            'latency': entry_latency(entry, api, record),
            'media': entry.get('媒体通过') or '',
        }

    aggregates = []
    agg_map = {}
    id_to_key = {}
    url_to_key = {}
    api_to_aggs = defaultdict(set)
    plugin_to_aggs = defaultdict(set)
    for source in source_rows:
        report = source.get('report') or {}
        raw_entries = report.get('站点检查') or []
        if not raw_entries:
            continue
        entries = [make_entry(entry) for entry in raw_entries if isinstance(entry, dict)]
        value = str(source.get('value') or '')
        key = str(source.get('id'))
        agg = _aggregate(key, value, source.get('kind', ''), entries,
                         report.get('checked') or stamp(source.get('checked')))
        aggregates.append(agg)
        agg_map[key] = agg
        id_to_key[key] = key
        if value:
            url_to_key[url_key(value)] = key
        for entry in agg['entries']:
            if entry['api_key']:
                api_to_aggs[entry['api_key']].add(key)
            if entry['state'] == 'passed' and entry['api_key']:
                api_names.setdefault(entry['api_key'], set()).add(entry['name'])
            if norm(entry['name']) in plugin_by_name:
                plugin_to_aggs[norm(entry['name'])].add(key)

    for warehouse in catalog.get('vod_warehouses') or []:
        wurl = str(warehouse.get('id') or '')
        if not wurl:
            continue
        key = url_to_key.get(url_key(wurl))
        if key is None:
            entries = []
            for site in warehouse.get('sites') or []:
                if not isinstance(site, dict):
                    continue
                api = str(site.get('api') or '')
                stats = health.get(api.rstrip('/')) or health.get(api) or {}
                if url_key(api) in blocked_urls:
                    state = 'blocked'
                    result = '已屏蔽'
                elif stats and all(str((stats.get('阶段检查') or {}).get(stage, '')).startswith('通过')
                                   for stage in STAGES):
                    state, result = 'passed', '五项检查通过'
                elif api in published:
                    state, result = 'passed', '已发布'
                else:
                    state, result = 'failed', '未进入已发布源'
                entries.append({'name': str(site.get('name') or host(api)), 'api': api,
                                'api_key': url_key(api), 'type': 'CMS', 'state': state,
                                'result': result, 'stages': stats.get('阶段检查') or {},
                                'latency': latency_of(stats.get('平均起播探测秒')), 'media': ''})
            key = 'w:' + str(len(agg_map) + 1)
            agg = _aggregate(key, wurl, 'vod_warehouse', entries, stamp(catalog.get('checked')))
            aggregates.append(agg)
            agg_map[key] = agg
            url_to_key[url_key(wurl)] = key
        for site in warehouse.get('sites') or []:
            if isinstance(site, dict) and site.get('api'):
                api_to_aggs[url_key(site['api'])].add(key)

    for row in records.values():
        for sid in row.get('source_ids') or []:
            key = id_to_key.get(str(sid))
            if key:
                plugin_to_aggs[norm(row.get('name'))].add(key)
        for alias in [row.get('name')] + list(row.get('aliases') or []):
            if alias:
                plugin_to_aggs[norm(alias)].update(plugin_to_aggs.get(norm(row.get('name')), set()))

    passed = []
    seen = set()
    for api, stats in health.items():
        if not isinstance(stats, dict) or url_key(api) in blocked_urls:
            continue
        stages = stats.get('阶段检查') or {}
        if not all(str(stages.get(stage, '')).startswith('通过') for stage in STAGES):
            continue
        key = ('cms', api.rstrip('/'))
        if key in seen:
            continue
        seen.add(key)
        names = api_names.get(url_key(api), set())
        passed.append({
            'name': next(iter(names)) if names else host(api),
            'api': api, 'host': host(api), 'type': 'CMS',
            'published': api in published,
            'status': '已发布 · 五项通过' if api in published else '五项通过 · 未发布',
            'latency': latency_of(stats.get('平均起播探测秒')),
            'media': f"{stats.get('媒体通过', 0)} / {stats.get('已测', 0)}",
            'stages': stages,
            'warehouses': sorted(api_to_aggs.get(url_key(api), set())),
            'checked': stats.get('checked') or catalog.get('checked'),
            'reason': '',
        })
    for api in published:
        if url_key(api) in blocked_urls:
            continue
        key = ('cms', api.rstrip('/'))
        if key in seen:
            continue
        stats = health.get(api) or {}
        seen.add(key)
        names = api_names.get(url_key(api), set())
        passed.append({
            'name': next(iter(names)) if names else host(api),
            'api': api, 'host': host(api), 'type': 'CMS',
            'published': True, 'status': '已发布 · 待测活',
            'latency': latency_of(stats.get('平均起播探测秒')),
            'media': f"{stats.get('媒体通过', 0)} / {stats.get('已测', 0)}" if stats else '—',
            'stages': stats.get('阶段检查') or {},
            'warehouses': sorted(api_to_aggs.get(url_key(api), set())),
            'checked': stats.get('checked') or catalog.get('checked'),
            'reason': '',
        })

    for row in records.values():
        review = row.get('review') or {}
        if not (row.get('passed') and review.get('ok')):
            continue
        if norm(row.get('name')) in blocked_names:
            continue
        if fake_pass(row.get('阶段检查'), row.get('原因')):
            continue
        key = ('plugin', str(row.get('id') or row.get('name')))
        if key in seen:
            continue
        seen.add(key)
        seconds = latency_of(review.get('seconds')) or latency_of(row.get('elapsed'))
        passed.append({
            'name': str(row.get('name') or ''),
            'api': str((row.get('site') or {}).get('api') or row.get('runtime') or ''),
            'host': host((row.get('site') or {}).get('api')),
            'type': str(row.get('runtime') or '插件'),
            'published': False,
            'status': '插件三项通过 · 未发布',
            'latency': seconds,
            'media': '—',
            'stages': row.get('阶段检查') or {},
            'warehouses': sorted(plugin_to_aggs.get(norm(row.get('name')), set())),
            'checked': row.get('checked'),
            'reason': '',
        })

    for row in passed:
        consensus = 0
        for key in set(row['warehouses']):
            agg = agg_map.get(key)
            if not agg:
                continue
            for entry in agg['entries']:
                if entry['state'] != 'passed':
                    continue
                if (row['api'] and entry['api_key'] and entry['api_key'] == url_key(row['api'])) or \
                        norm(entry['name']) == norm(row['name']):
                    consensus += 1
                    break
        row['consensus'] = consensus

    aggregates.sort(key=lambda row: (-row['passed'], row['rate'] if row['rate'] is not None else 999,
                                     -row['failed'], row['label']))
    passed.sort(key=lambda row: (-row['consensus'], row['latency'] is None, row['latency'] or 0, row['name']))
    summary = {
        'passed': len(passed),
        'published': sum(1 for row in passed if row['published']),
        'fastest': passed[0]['latency'] if passed and passed[0]['latency'] is not None else None,
        'aggregates': len(aggregates),
        'site_passed': sum(agg['passed'] for agg in aggregates),
        'site_failed': sum(agg['failed'] for agg in aggregates),
        'site_filtered': sum(agg['filtered'] for agg in aggregates),
        'site_pending': sum(agg['pending'] for agg in aggregates),
        'site_blocked': sum(agg['blocked'] for agg in aggregates),
    }
    return passed, aggregates, summary, agg_map
