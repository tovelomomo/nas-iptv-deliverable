import base64
import datetime as dt
import hashlib
import json
import math
import re
import subprocess
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit, urlunsplit

from .core import cms_url, fetch, json_fetch
from .vod_policy import station_decision, content_allowed

SECTIONS = {
    'featured': '推荐', 'movie': '电影', 'series': '电视剧', 'short': '短剧',
    'animation': '动漫', 'variety': '综艺', 'documentary': '纪录片', 'other': '其他',
}
GENRES = ('动作', '喜剧', '爱情', '科幻', '悬疑', '惊悚', '剧情', '犯罪', '历史', '纪录')
YEARS = ('2026', '2025', '2024', '2023', '2022', '2021', '2020')


def category(item):
    label = str(item.get('type_name') or '')
    if re.search(r'短剧|短劇|短剧大全|爽剧|爽劇', label):
        return 'short'
    if re.search(r'动漫|动画|動漫|動畫', label):
        return 'animation'
    if re.search(r'[纪紀记記][录錄]片', label):
        return 'documentary'
    if re.search(r'综艺|綜藝', label):
        return 'variety'
    if re.search(r'剧集|电视剧|连续剧|連續劇|電視劇|国产剧|國產劇|[港台日韩欧美国泰]剧|[美韓日泰港台]劇', label):
        return 'series'
    if re.search(r'电影|電影|战争片|戰爭片|武侠片|灾难片|奇幻片|恐怖片|家庭片|西部片|传记片', label) or any(genre in label for genre in GENRES):
        return 'movie'
    return 'other'


BROWSE_SECTIONS = ('movie', 'series', 'variety', 'documentary', 'animation', 'short')


def normalized_title(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return ''.join(char for char in text if char.isalnum())


def number_value(value):
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or '').strip().replace(',', '')
    match = re.match(r'^(-?\d+(?:\.\d+)?)\s*([万亿wW])?', text)
    if not match:
        return 0.0
    result = float(match.group(1))
    suffix = match.group(2)
    if suffix in ('万', 'w', 'W'):
        result *= 10000
    elif suffix == '亿':
        result *= 100000000
    return result


def time_value(value):
    try:
        return dt.datetime.strptime(str(value)[:19], '%Y-%m-%d %H:%M:%S').timestamp()
    except (TypeError, ValueError):
        return 0.0


def hot_score(row, source_count=1, rank=99):
    """Rank featured candidates by cross-source consensus, hits, rating and freshness."""
    hits = sum(math.log10(1 + min(number_value(row.get(key)), 1000000)) * weight
               for key, weight in (('vod_hits_day', 2.5), ('vod_hits_week', 1.8),
                                   ('vod_hits_month', 1.2), ('vod_hits', 0.8)))
    rating = max(number_value(row.get('vod_score')), number_value(row.get('vod_douban_score')),
                 number_value(row.get('vod_score_all')))
    votes = math.log10(1 + min(number_value(row.get('vod_score_num')), 1000000)) * 0.5
    age = max(0.0, (time.time() - time_value(row.get('vod_time'))) / 86400) if row.get('vod_time') else 90
    freshness = max(0.0, 4 - age / 7.5)
    consensus = min(source_count, 12) * 2
    rank_bonus = max(0.0, 2 - rank / 15)
    return hits + min(rating, 10) * 2 + votes + freshness + consensus + rank_bonus


def playback_routes(item):
    """Read complete CMS episode groups; empty trailing delimiters are not episodes."""
    routes, seen = [], set()
    for group in str(item.get('vod_play_url') or '').split('$$$'):
        episodes = []
        for part in group.split('#'):
            label, separator, url = part.strip().partition('$')
            if not separator:
                url, label = label, '播放'
            url = url.strip()
            if urlsplit(url).scheme in ('http', 'https'):
                episodes.append((label.strip() or '播放', url))
        identity = tuple(url for _, url in episodes)
        if identity and identity not in seen:
            seen.add(identity)
            routes.append(episodes)
    return routes


def short_episode_count(item):
    return max((len(route) for route in playback_routes(item)), default=0)


def short_presentation(item):
    if category(item) != 'short':
        return item
    count = short_episode_count(item)
    if not count:
        return item
    remarks = str(item.get('vod_remarks') or '')
    if count > 1:
        label = f'分集·{count}集'
        if re.search(r'更新|连载|連載', remarks):
            label = f'分集·更新至{count}集'
    else:
        route = playback_routes(item)[0]
        if not re.search(r'全集|合集|合全集', remarks + route[0][0]):
            return item | {'vod_remarks': remarks or '单条播放'}
        total = str(item.get('vod_total') or '')
        label = f'全集合集·{total}集合一' if total.isdigit() and int(total) > 1 else '全集合集·单个长视频'
    return item | {'vod_remarks': label}


def aggregate_playback(entries, route_health=None):
    """Preserve all episodes, prefer episodic shorts, remove identical mirror routes."""
    routes, seen = [], set()
    route_health = route_health or {}
    short = any(category(item) == 'short' for item in entries)
    for index, item in enumerate(entries, 1):
        for j, episodes in enumerate(playback_routes(item), 1):
            identity = tuple(url for _, url in episodes)
            if identity in seen:
                continue
            seen.add(identity)
            episodic = len(episodes) > 1
            direct = any(urlsplit(url).path.lower().endswith(('.m3u8', '.mp4', '.flv')) for _, url in episodes)
            prefix = ('分集' if episodic else '全集合集' if re.search(
                r'全集|合集', str(item.get('vod_remarks') or '') + episodes[0][0]) else '单条') + '·' if short else ''
            if short and not episodic and prefix.startswith('全集合集'):
                episodes = [('全集合集（完整长视频）', episodes[0][1])]
            host = urlsplit(episodes[0][1]).hostname or ''
            latency, failures = route_health.get(host, (8, 0))
            health = float(latency) + int(failures) * 4
            routes.append((not episodic if short else False, not direct, health, index,
                           f'{prefix}来源{index}·线路{j}', episodes))
    routes.sort(key=lambda route: route[:4])
    return {'vod_play_from': '$$$'.join(row[4] for row in routes),
            'vod_play_url': '$$$'.join('#'.join(label + '$' + url for label, url in row[5]) for row in routes)}


def matching_short_series(original, candidate):
    """Only attach an exact-title episodic edition, with corroborating metadata."""
    from unicodedata import normalize
    title = lambda row: ''.join(normalize('NFKC', str(row.get('vod_name') or '')).casefold().split())
    if not title(original) or title(original) != title(candidate) or category(candidate) != 'short':
        return False
    if short_episode_count(candidate) <= 1:
        return False
    actors = lambda row: set(filter(None, re.split(r'[,，、/\s]+', str(row.get('vod_actor') or ''))))
    if actors(original) and actors(candidate) and not actors(original).intersection(actors(candidate)):
        return False
    year, other_year = original.get('vod_year'), candidate.get('vod_year')
    if year and other_year and str(year) != str(other_year):
        return str(original.get('vod_total')) == str(short_episode_count(candidate))
    return True


def mainland_variety(item):
    label = str(item.get('type_name') or '')
    area = str(item.get('vod_area') or '')
    return bool(re.search(r'大陆|內地|内地|中國大陸|中国大陆', label + ' ' + area)
                or area.strip() in ('中国', '中國'))


def vod_categories(classes):
    grouped = {section: [] for section in BROWSE_SECTIONS}
    for row in classes:
        if not isinstance(row, dict) or row.get('type_id') is None:
            continue
        if not content_allowed(row):
            continue
        section = category(row)
        label = str(row.get('type_name') or '')
        if section in grouped and not re.search(r'解说|解說|预告|預告|伦理|倫理', label):
            grouped[section].append((str(row['type_id']), label, str(row.get('type_pid') or '0')))
    result = {}
    for section, items in grouped.items():
        if section == 'variety':
            mainland = [item for item in items if mainland_variety({'type_name': item[1]})]
            if mainland:
                items = mainland
        preferred = {
            'movie': ('剧情片', '喜剧片', '动作片'),
            'series': ('国产剧', '欧美剧', '香港剧'),
            'animation': ('国产动漫', '日韩动漫', '欧美动漫'),
        }.get(section, ())
        items.sort(key=lambda item: preferred.index(item[1]) if item[1] in preferred else len(preferred))
        if items:
            result[section] = [item[0] for item in items[:3 if preferred else 1]]
    return result


def cms_section(url, ids, page=1, keyword='', timeout=4, budget=6):
    batches, last_page = [], 0
    started = time.monotonic()
    for type_id in ids[:3]:
        remaining = budget - (time.monotonic() - started)
        if remaining <= 0:
            break
        try:
            params = {'ac': 'detail', 't': type_id, 'pg': page}
            if keyword:
                params['wd'] = keyword
            data = json_fetch(cms_url(url, **params), timeout=max(1, min(timeout, remaining)))
            listing = data.get('list', [])
            if isinstance(listing, list):
                batches.append([row for row in listing if isinstance(row, dict)])
                last_page = max(last_page, int(data.get('pagecount') or page))
        except (AttributeError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            continue
    return [row for group in zip_longest(*batches) for row in group if row is not None], last_page


def unwrap_config(content):
    content = content.strip()
    if content.startswith('{'):
        return content
    prefix = re.search(r'[A-Za-z0-9]{8}\*\*', content)
    if prefix:
        content = base64.b64decode(content[prefix.end():]).decode('utf-8-sig').strip()
    if not content.startswith('2423'):
        return content
    packet = bytes.fromhex(content)
    end = packet.index(b'#$')
    key = packet[2:end].lower()
    iv = packet[-13:].lower()
    payload = packet[end + 2:-13]
    if not 1 <= len(key) <= 16 or not payload or len(payload) % 16:
        raise ValueError('TVBox 封装格式无效')
    result = subprocess.run(['openssl', 'enc', '-d', '-aes-128-cbc',
                             '-K', key.ljust(16, b'0').hex(), '-iv', iv.ljust(16, b'0').hex()],
                            input=payload, capture_output=True, timeout=5)
    if result.returncode:
        raise ValueError('TVBox 封装解码失败')
    return result.stdout.decode('utf-8-sig')


def parse_config(body):
    content = unwrap_config(body.decode('utf-8-sig'))
    # Recognize complete plain URL lines before removing JSON // comments.
    if not content.lstrip().startswith(('{', '[')):
        rows = []
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith(('#', '//')):
                continue
            match = re.fullmatch(r'(?:(.*?)\s*[,，|]\s*)?(https?://[^\s<>"\']+)', line)
            if not match:
                rows = []
                break
            rows.append({'name': (match[1] or '').strip(), 'url': match[2]})
        if rows:
            return {'urls': rows}
    pattern = r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/'
    content = re.sub(pattern, lambda m: m[0] if m[0].startswith('"') else '', content)
    content = re.sub(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', lambda m: m[1] or '', content)
    try:
        data = json.loads(content)
    except json.JSONDecodeError as error:
        # Some published TVBox lists omit quotes around a site's identifier.
        token = re.match(r'[\w.-]+(?=\s*[,}])', content[error.pos:])
        if not token or not re.search(r'"key"\s*:\s*$', content[:error.pos]):
            raise
        content = content[:error.pos] + json.dumps(token[0]) + content[error.pos + len(token[0]):]
        data = json.loads(content)
    if isinstance(data, list):
        data = {'sites': data} if any(isinstance(row, dict) and 'api' in row for row in data) else {'urls': data}
    if isinstance(data, dict):
        if 'sites' in data and not isinstance(data['sites'], list):
            raise ValueError('TVBox sites 必须是列表')
        references = []
        for key in ('urls', 'storeHouse', 'list'):
            for row in data.get(key, []) if isinstance(data.get(key), list) else []:
                if isinstance(row, str):
                    references.append({'url': row, 'name': ''})
                elif isinstance(row, dict):
                    url = row.get('url') or row.get('sourceUrl')
                    if isinstance(url, str) and url.strip():
                        references.append({'url': url.strip(), 'name': row.get('name') or row.get('sourceName') or ''})
        if references or 'urls' in data or 'storeHouse' in data:
            data['urls'] = references
    if not isinstance(data, dict) or not any(isinstance(data.get(key), list) for key in ('urls', 'sites')):
        raise ValueError('非 TVBox 配置')
    return data


def vod_identity(url):
    parsed = urlsplit(url)
    path = re.sub(r'/at/json/?$', '', parsed.path.rstrip('/'))
    return (parsed.hostname, path,
            tuple(sorted((key, value) for key, value in parse_qsl(parsed.query)
                         if key not in ('ac', 'pg', 'ids') and (key, value) != ('at', 'json'))))


def blocked_vod_source(url, blocked=None):
    if blocked is None:
        from .store import read
        blocked = read('vod-source-blocklist.json', {})
    identity = vod_identity(url)
    for item in blocked.get('urls', []):
        try:
            if vod_identity(item) == identity:
                return True
        except (ValueError, TypeError):
            continue
    return False


def config_link(base, reference):
    proxy = re.match(r'^(https?://[^/]+)/(https?://.+)$', base)
    if proxy and reference.startswith(('./', '../')):
        return proxy[1] + '/' + urljoin(proxy[2], reference)
    return urljoin(base, reference)


def canonical_asset(url):
    # Different GitHub mirrors identify the same upstream file.
    embedded = re.search(r'https?://raw\.githubusercontent\.com/.+', url)
    if embedded:
        url = embedded[0]
    url = url.replace('/refs/heads/', '/')
    parsed = urlsplit(url)
    if parsed.hostname == 'raw.githubusercontent.com':
        url = urlunsplit(parsed._replace(scheme='https'))
    match = re.match(r'^/gh/([^/]+)/([^/@]+)@([^/]+)/(.*)', parsed.path)
    if parsed.hostname and parsed.hostname.endswith('jsdelivr.net') and match:
        return 'https://raw.githubusercontent.com/' + '/'.join(match.groups())
    return url


def plugin_descriptor(site, base, spider=''):
    api = site.get('api') or ''
    api = config_link(base, api) if isinstance(api, str) and not api.startswith('csp_') else api
    ext = site.get('ext', '')
    if isinstance(ext, str) and ext.startswith(('http://', 'https://', './', '../')):
        ext = config_link(base, ext)
    jar = site.get('jar') or spider or ''
    if isinstance(jar, str) and jar:
        jar = config_link(base, jar.split(';', 1)[0])
    runtime = 'PY' if isinstance(api, str) and re.search(r'\.py(?:$|\?)', api) else 'JS' if isinstance(api, str) and re.search(r'\.js(?:$|\?)', api) else 'JAR'
    def canonical(value):
        if isinstance(value, str) and value.lstrip().startswith(('{', '[')):
            try:
                return canonical(json.loads(value))
            except ValueError:
                pass
        if isinstance(value, str) and value.startswith(('http://', 'https://')):
            return canonical_asset(value)
        if isinstance(value, dict):
            return {key: canonical(val) for key, val in value.items()}
        if isinstance(value, list):
            return [canonical(val) for val in value]
        return value
    identity = {'runtime': runtime, 'api': canonical(api), 'ext': canonical(ext)}
    if runtime == 'JAR':
        identity['jar'] = canonical(jar)
    key = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]
    return {'id': key, 'name': str(site.get('name') or site.get('key') or '未命名')[:120],
            'runtime': runtime, 'api': api, 'ext': ext, 'jar': jar, 'config': base}


def inspect_configs(roots, collect_warehouses=False, check_dependencies=True):
    from .store import settings
    policy = settings()
    pending = list(dict.fromkeys(roots))
    visited, endpoints = set(), set()
    labels, warehouses, client_warehouses = {}, [], []
    checks = []
    assets = set()
    site_checks = []
    plugins = {}
    report = {'点播配置读取成功': 0, '点播配置读取失败': 0, '需客户端插件的站点': 0,
              '发现站点': 0, '内容规则过滤站点': 0}
    def load(url):
        try:
            base, body = fetch(quote(url, safe=':/?%&=+#@'), timeout=12)
        except Exception as exc:
            reason = str(exc) if type(exc) is ValueError else type(exc).__name__
            return '', {}, reason
        try:
            return base, parse_config(body), ''
        except (ValueError, OSError, subprocess.TimeoutExpired):
            return '', {}, '配置非标准 JSON，可能需要客户端解析'
    with ThreadPoolExecutor(max_workers=8) as pool:
        for _ in range(8):
            available = [url for url in dict.fromkeys(pending) if url not in visited]
            batch = available[:256-len(visited)]
            if not batch:
                break
            visited.update(batch)
            pending = available[len(batch):]
            for url, (base, data, error) in zip(batch, pool.map(load, batch)):
                sites = []
                for site in data.get('sites', []):
                    if not isinstance(site, dict):
                        continue
                    report['发现站点'] += 1
                    allowed, reason = station_decision(site, policy['vod_keep_keywords'], policy['vod_block_keywords'])
                    if allowed:
                        sites.append(site)
                    else:
                        report['内容规则过滤站点'] += 1
                        site_checks.append({'站点': str(site.get('name') or site.get('key') or '未命名')[:120],
                                            '类型': str(site.get('type')), '结果': '已过滤 · ' + reason})
                plugin_names = [str(site.get('name', ''))[:80] for site in sites if str(site.get('type')) == '3']
                checks.append({'地址': urlsplit(url).hostname or '', '路径': urlsplit(url).path[:120],
                               '结果': error or ('配置可读，含客户端插件' if plugin_names else '配置可读'),
                               '插件站点': plugin_names})
                report['点播配置读取成功' if data else '点播配置读取失败'] += 1
                report['短剧客户端插件'] = report.get('短剧客户端插件', 0) + sum(
                    '短剧' in name or '短劇' in name or '红果' in name for name in plugin_names)
                spider = data.get('spider')
                if plugin_names and isinstance(spider, str) and spider:
                    assets.add(('JAR', config_link(base, spider.split(';', 1)[0])))
                warehouse_sites = []
                for site in sites:
                    if not isinstance(site, dict):
                        continue
                    api = site.get('api')
                    if str(site.get('type')) == '3':
                        report['需客户端插件的站点'] += 1
                        descriptor = plugin_descriptor(site, base, spider)
                        runtime = descriptor['runtime']
                        plugins.setdefault(descriptor['id'], descriptor)
                        site_checks.append({'站点': str(site.get('name') or site.get('key') or '未命名')[:120],
                                            '类型': runtime, '_plugin_id': descriptor['id'],
                                            '结果': '待运行验证 · ' + runtime + ' 插件，配置可读不代表可播放'})
                        site_jar = site.get('jar')
                        if isinstance(site_jar, str) and site_jar:
                            assets.add(('JAR', config_link(base, site_jar.split(';', 1)[0])))
                        if isinstance(api, str) and api.startswith(('http://', 'https://', './')):
                            if '.js' in api:
                                assets.add(('JS', config_link(base, api)))
                            if '.py' in api:
                                assets.add(('PY', config_link(base, api)))
                    if str(site.get('type')) in ('0', '1') and isinstance(api, str) and api.startswith(('http://', 'https://', '//', '/')):
                        endpoint = config_link(base, api)
                        parsed = urlsplit(endpoint)
                        if parsed.scheme in ('http', 'https'):
                            path = parsed.path.replace('/provide/vod/at/xml', '/provide/vod/at/json')
                            endpoint = urlunsplit(parsed._replace(path=path))
                            endpoints.add(endpoint)
                            site_checks.append({'站点': str(site.get('name') or parsed.hostname)[:120],
                                                '类型': 'CMS', '结果': '待逐站检测', '_api': endpoint})
                            if collect_warehouses:
                                warehouse_sites.append({'api': endpoint, 'name': str(site.get('name') or parsed.hostname)[:100]})
                if collect_warehouses and (warehouse_sites or plugin_names):
                    filename = unquote(urlsplit(url).path.rstrip('/').rsplit('/', 1)[-1])
                    name = labels.get(url) or filename or urlsplit(url).hostname
                    if warehouse_sites:
                        warehouses.append({'id': url, 'name': name, 'sites': warehouse_sites})
                    if plugin_names:
                        client_warehouses.append({'url': url, 'name': name, 'plugins': len(plugin_names)})
                for row in data.get('urls', []):
                    if isinstance(row, dict) and isinstance(row.get('url'), str):
                        try:
                            child = config_link(base, row['url'])
                            if urlsplit(child).scheme in ('http', 'https'):
                                pending.append(child)
                                name = row.get('name')
                                if isinstance(name, str) and name.strip():
                                    labels.setdefault(child, name.strip()[:120])
                            else:
                                checks.append({'地址': '', '路径': row['url'][:120],
                                               '结果': '跳过：非 HTTP 地址，NAS 无法读取设备本地文件', '插件站点': []})
                                report['跳过非网络配置'] = report.get('跳过非网络配置', 0) + 1
                        except ValueError:
                            continue
    report['未展开子配置'] = len(set(pending) - visited)
    report['提取标准点播接口'] = len(endpoints)
    report['站点检查'] = site_checks
    report['插件候选'] = list(plugins.values())
    def check_asset(entry):
        kind, url = entry
        try:
            _, body = fetch(quote(url, safe=':/?%&=+#@'), limit=16_000_000, timeout=10)
            valid = body.startswith(b'PK') if kind == 'JAR' else bool(body.strip()) and not body.lstrip().startswith(b'<')
            status = '依赖文件可获取' if valid else '依赖内容类型不匹配'
        except Exception:
            status = '依赖文件无法获取'
        try:
            parsed = urlsplit(url)
            hostname, path = parsed.hostname or '', parsed.path[:120]
        except ValueError:
            hostname, path = '', ''
        return {'地址': hostname, '路径': path, '结果': kind + ' · ' + status, '插件站点': []}
    if check_dependencies:
        with ThreadPoolExecutor(max_workers=6) as pool:
            checks.extend(pool.map(check_asset, sorted(assets, key=lambda entry: (entry[0] != 'PY', entry))))
    report['子配置检查'] = checks
    if collect_warehouses:
        report['原仓来源映射'] = warehouses
        report['原生插件仓映射'] = client_warehouses
    return sorted(endpoints), report
