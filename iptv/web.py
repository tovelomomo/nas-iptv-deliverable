import base64
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import time
import threading
import unicodedata
from collections import OrderedDict, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from urllib.parse import urlsplit, urljoin
from itsdangerous import URLSafeTimedSerializer, BadSignature

from flask import Flask, Response, abort, redirect, render_template, request, send_file

from .core import ball_session, cms_url, json_fetch, fetch
from .lineup import (add_channel_filters, candidate_rows, channel_blocked, channel_filters,
                     channel_sort_key, chinese_channel, filtered_keys, healthy_rows,
                     remove_channel_filters, row_key)
from .vod import (BROWSE_SECTIONS, GENRES, SECTIONS, YEARS, blocked_vod_source,
                  category, cms_section, hot_score, mainland_variety, normalized_title, vod_identity)
from .vod import (aggregate_playback, matching_short_series, playback_routes,
                  short_episode_count, short_presentation)
from .source_report import build_report as build_source_report
from .store import DEFAULTS, PUBLIC, db, enqueue, init, read, settings
from .vod_policy import content_allowed, normalized

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 2_200_000
init()
ADMIN = os.getenv('IPTV_ROLE', 'admin') == 'admin'
EMPTY = {'live': [], 'vod': []}
VOD_IO = ThreadPoolExecutor(max_workers=24)
VOD_EXPANSIONS = ThreadPoolExecutor(max_workers=2)
VOD_MEDIA_IO = ThreadPoolExecutor(max_workers=8)
VOD_MEDIA_CACHE = OrderedDict()
VOD_MEDIA_NEXT = {}
VOD_MEDIA_CACHE_BYTES = 0
VOD_MEDIA_CACHE_LIMIT = 96 * 1024 * 1024
VOD_MEDIA_PENDING = {}
VOD_MEDIA_LOCK = threading.Lock()
VOD_PENDING = {}
VOD_PENDING_LOCK = threading.Lock()


def rows():
    from .review import blocked
    from .sports import quality_reason
    catalog = read('catalog.json', EMPTY)
    live = [(row['group'], row['name'], [line.get('variant_url') or line['url'] for line in row['lines'] if not blocked(line['url'])]) for row in catalog['live']]
    live = [row for row in live if row[2]]
    sports = read('sports.json', {})
    if sports.get('published', 0) > time.time() - 3900:
        config = settings()
        for group, title, links in sports['rows']:
            good = [link for link in links if not blocked(link) and not quality_reason(sports.get('routes', {}).get(link.rsplit('/', 1)[-1].split('.')[0], {}), config)]
            if good:
                live.append((group, title, good))
    return live


def request_base():
    base = request.host_url.rstrip('/')
    if not ADMIN and request.headers.get('X-Forwarded-Proto') == 'https':
        base = 'https://' + request.host
    return base


def local_base():
    configured = os.getenv('LOCAL_BASE_URL', '').strip().rstrip('/')
    if configured:
        return configured
    host = urlsplit(request_base()).hostname or ''
    try:
        address = ipaddress.ip_address(host)
        if address.is_private or address.is_loopback:
            return f'http://{host}:{os.getenv("IPTV_PUBLIC_PORT", "18881")}'
    except ValueError:
        pass
    return request_base()


def public_base():
    return os.getenv('PUBLIC_BASE_URL', '').strip().rstrip('/')


def subscription_bases():
    local = local_base()
    public = public_base()
    if public and public != local:
        online_first = urlsplit(request.host_url).hostname == urlsplit(public).hostname
        return ([('在线', public, 'online'), ('本地', local, 'local')] if online_first
                else [('本地', local, 'local'), ('在线', public, 'online')])
    return [('本地', local, 'local')]


def absolute(url, base=None):
    if not url.startswith('/'):
        return url
    if base is None:
        base = local_base()
        mode = request.args.get('base')
        if mode == 'online' and public_base():
            base = public_base()
    return base.rstrip('/') + url


@app.get('/live.txt')
def live_txt():
    groups = defaultdict(list)
    for group, name, urls in rows():
        groups[group].append(name + ',' + '#'.join(map(absolute, urls)))
    result = '\n\n'.join(f'{group},#genre#\n' + '\n'.join(channels) for group, channels in groups.items())
    return Response(result + '\n', mimetype='text/plain')


@app.get('/live.m3u')
def m3u():
    lines = ['#EXTM3U']
    for group, name, urls in rows():
        lines.extend([f'#EXTINF:-1 group-title="{group}",{name}', absolute(urls[0])])
    return Response('\n'.join(lines) + '\n', mimetype='audio/x-mpegurl')


@app.get('/tvbox.json')
def tvbox():
    bases = subscription_bases()
    multiple = len(bases) > 1
    lives = [{'name': '电视台与赛事' + (f' · {label}' if multiple else ''), 'type': 0,
              'url': absolute('/live.txt?base=' + mode, base)}
             for label, base, mode in bases]
    sites = [{'key': f'nas-vod-{mode}' if multiple else 'nas-vod',
              'name': 'NAS 聚合点播' + (f' · {label}' if multiple else ''), 'type': 1,
              'api': absolute('/vod?base=' + mode, base), 'searchable': 1,
              'quickSearch': 1, 'filterable': 1}
             for label, base, mode in bases]
    return {'lives': lives, 'sites': sites}


VOD_LABELS = {'ffzyapi.com': '非凡影视', 'lziapi.com': '量子资源',
              'bfzyapi.com': '暴风资源', 'suoniapi.com': '索尼影视'}


def source_label(url):
    hostname = urlsplit(url).hostname or '点播来源'
    return next((label for domain, label in VOD_LABELS.items()
                 if hostname == domain or hostname.endswith('.' + domain)), hostname)


def published_vod_sources(catalog):
    seen = set()
    blocked = read('vod-source-blocklist.json', {})
    for url in catalog['vod']:
        identity = vod_identity(url)
        if identity in seen or blocked_vod_source(url, blocked):
            continue
        seen.add(identity)
        yield url


def tv_site(key, title, endpoint, base=None):
    return {'key': key, 'name': title, 'type': 1, 'api': absolute(endpoint, base),
            'searchable': 1, 'quickSearch': 1, 'filterable': 1}


def subscription(payload):
    response = app.json.response(payload)
    response.headers['Cache-Control'] = 'no-store'
    return response


def yingshicang_warehouses(catalog):
    active = {vod_identity(url): url for url in published_vod_sources(catalog)}
    covered, result = set(), {}
    for warehouse in catalog.get('vod_warehouses', []):
        sites, seen = [], set()
        for site in warehouse['sites']:
            identity = vod_identity(site['api'])
            if identity not in active or identity in seen:
                continue
            seen.add(identity)
            covered.add(identity)
            url = active[identity]
            sites.append(tv_site('shixian-' + digest(url), site['name'], '/vod/source/' + digest(url)))
        if sites:
            result[digest(warehouse['id'])] = (warehouse['name'], sites)
    pool = [tv_site('shixian-' + digest(url), source_label(url), '/vod/source/' + digest(url))
            for identity, url in active.items() if identity not in covered]
    if pool:
        result['pool'] = ('视线 · 来源池', pool)
    return result


def plugin_review_ok(row, max_seconds=20):
    review = row.get('review') if isinstance(row.get('review'), dict) else {}
    if isinstance(review.get('ok'), bool) and not review['ok']:
        return False
    post = row.get('post_check')
    if isinstance(post, dict) and not post.get('ok', True):
        return False
    if float(row.get('elapsed') or 0) > max_seconds:
        return False
    stages = row.get('阶段检查') or {}
    text = ' '.join(str(row.get(key) or '') for key in ('原因', '加载错误'))
    text += ' ' + ' '.join(str(value) for value in stages.values())
    markers = ('验证接口', '请输入验证码', '扫码', '二维码', 'qrcode', 'captcha', 'verification',
               'verify/api.php', 'HTMLInsteadOfPlugin', '替代通过 · HTTP可达',
               'EmptyPlayList', 'JSONException', 'IOException: EmptyList',
               '__host_pending__', '爬虫组件加载失败', '$$$http://$$$')
    diag = json.dumps(row.get('诊断') or {}, ensure_ascii=False)
    text += ' ' + diag
    errors = [str(value) for value in (row.get('诊断') or {}).get('player_errors', []) if str(value).strip()]
    return (not any(marker in text.casefold() for marker in markers)
            and not errors
            and str(stages.get('播放', '')).startswith('通过')
            and str(stages.get('搜索', '')).startswith('通过')
            and str(stages.get('分类', '')).startswith(('通过', '替代通过')))


def plugin_selected(row, review_doc):
    accepted = review_doc.get('accepted') if isinstance(review_doc.get('accepted'), list) else None
    if accepted is None:
        return plugin_review_ok(row)
    identities = {str(row.get('id') or '')}
    site = row.get('site') or {}
    if str(site.get('key', '')).startswith('nas-plugin-'):
        identities.add(str(site['key'])[len('nas-plugin-'):])
    return bool(identities & {str(value) for value in accepted})


def manually_blocked_plugin(row, blocklist=None):
    blocklist = blocklist if blocklist is not None else read('plugin-blocklist.json', {})
    manual = {str(value) for value in blocklist.get('manual_names', []) if str(value).strip()}
    names = {str(row.get('name') or '')} | {str(value) for value in (row.get('aliases') or [])}
    return bool(manual & names)


def blocked_plugin(row, blocklist=None):
    blocklist = blocklist if blocklist is not None else read('plugin-blocklist.json', {})
    manual = {str(value) for value in blocklist.get('manual_names', []) if str(value).strip()}
    names = {str(row.get('name') or '')} | {str(value) for value in (row.get('aliases') or [])}
    if manual & names:
        return True
    identities = {str(row.get('id') or '')}
    site = row.get('site') or {}
    if site.get('key'):
        identities.add(str(site['key']))
        if str(site['key']).startswith('nas-plugin-'):
            identities.add(str(site['key'])[len('nas-plugin-'):])
    identities.discard('')
    for item in blocklist.get('entries', []):
        ids = set(item.get('ids') or [])
        if not ids and item.get('id'):
            ids = {item['id']}
        if identities & ids:
            return True
    return False


def recent_hongguo():
    result = read('hongguo-plugin.json', {})
    complete = all(result.get('阶段检查', {}).get(stage, '').startswith('通过')
                   for stage in ('首页', '分类', '搜索', '详情', '播放'))
    if result.get('passed') and complete and time.time() - result.get('checked', 0) <= 45 * 60:
        return result
    return {}


def hongguo_site(base=None):
    return {'key': 'shixian-hongguo', 'name': '红果短剧', 'type': 3,
            'api': absolute('/plugin/hongguo.py', base),
            'searchable': 1, 'quickSearch': 1, 'filterable': 1}


@app.get('/yingshicang/hongguo.json')
def yingshicang_hongguo():
    return subscription({'sites': [hongguo_site()] if recent_hongguo() else []})


@app.get('/plugin/hongguo.py')
def hongguo_script():
    result = recent_hongguo()
    if not result:
        abort(404)
    return Response(base64.b64decode(result['script']), mimetype='text/plain',
                    headers={'Cache-Control': 'no-store'})


@app.get('/yingshicang.json')
def yingshicang():
    bases = subscription_bases()
    urls = [{'url': absolute('/yingshicang-vod.json?base=' + mode, base),
             'name': f'视线 · 全源点播 · {label}' if len(bases) > 1 else '视线 · 全源点播'}
            for label, base, mode in bases]
    return subscription({'urls': urls, 'vip': []})


@app.get('/yingshicang-vod.json')
def yingshicang_vod():
    catalog = read('catalog.json', EMPTY)
    mode = request.args.get('base')
    base = local_base() if mode == 'local' else public_base() if mode == 'online' else None
    sites = [tv_site('shixian-vod-home', '视线 · 全源点播', '/vod/yingshicang', base)]
    if any(sections.get('short', {}).get('list') for sections in catalog.get('vod_sections', {}).values()):
        sites.append(tv_site('shixian-short', '短剧 · 聚合首页', '/vod/yingshicang/short', base) | {'filterable': 0})
    plugin_results = read('plugin-results.json', {})
    review_doc = read('plugin-review.json', {})
    blocklist = read('plugin-blocklist.json', {})
    with db() as conn:
        enabled = {row[0] for row in conn.execute('SELECT id FROM sources WHERE enabled=1')}
    native = [row for row in plugin_results.get('records', []) if row.get('passed') and row.get('site')
              and set(row.get('source_ids', [])) & enabled
              and time.time() - row.get('checked', 0) < 31 * 3600
              and str(row.get('阶段检查', {}).get('播放', '')).startswith('通过')
              and str(row.get('阶段检查', {}).get('搜索', '')).startswith('通过')
              and str(row.get('阶段检查', {}).get('分类', '')).startswith(('通过', '替代通过'))
              and plugin_review_ok(row) and plugin_selected(row, review_doc)
              and not manually_blocked_plugin(row, blocklist)]
    native.sort(key=lambda row: (not bool(re.search(r'短剧|短劇|红果', row['name'])), row.get('elapsed', 9999), row['id']))
    unique_native, seen_sites = [], set()
    for row in native:
        site = row['site']
        signature = json.dumps([row['name'], site.get('api'), site.get('ext')], sort_keys=True, ensure_ascii=False)
        if signature in seen_sites:
            continue
        seen_sites.add(signature); unique_native.append(row)
    for row in unique_native[:settings()['vod_plugin_limit']]:
        site = dict(row['site'])
        for field in ('api', 'ext', 'jar'):
            if isinstance(site.get(field), str) and site[field].startswith('/plugin-assets/'):
                site[field] = absolute(site[field], base)
        # Client-side plugins run inside the TV box; searching all of them causes
        # ANR/crashes. Keep them browsable, but only server-side sites join search.
        site['searchable'] = 0
        site['quickSearch'] = 0
        sites.append(site)
    if recent_hongguo() and not any('红果' in row['name'] for row in unique_native):
        sites.append(hongguo_site(base))
    return subscription({'sites': sites})


@app.get('/plugin-assets/<filename>')
def plugin_asset(filename):
    if not re.fullmatch(r'[0-9a-f]{64}\.(?:js|py|jar)', filename):
        abort(404)
    path = PUBLIC / 'plugin-assets' / filename
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype='application/octet-stream' if filename.endswith('.jar') else 'text/plain', max_age=86400)


@app.get('/yingshicang/warehouse/<key>.json')
def yingshicang_warehouse(key):
    group = yingshicang_warehouses(read('catalog.json', EMPTY)).get(key)
    return subscription({'sites': group[1] if group else []})


@app.get('/feifan.json')
def feifan():
    return {'sites': [{'key': 'feifan-cms', 'name': '非凡影视', 'type': 1,
                       'api': 'https://cj.ffzyapi.com/api.php/provide/vod/at/json',
                       'searchable': 1, 'quickSearch': 1, 'filterable': 0}]}


@app.get('/sport/<int:source_id>.m3u8')
def sport(source_id):
    if not any(f'/sport/{source_id}.m3u8' in links for group, name, links in rows()):
        abort(404)
    try:
        response = redirect(ball_session(source_id), 302)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception:
        abort(502)


def vod_media_signer():
    with db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS internal_keys (name TEXT PRIMARY KEY, value TEXT)')
        conn.execute('INSERT OR IGNORE INTO internal_keys VALUES (?,?)', ('vod-media', os.urandom(32).hex()))
        secret = conn.execute('SELECT value FROM internal_keys WHERE name=?', ('vod-media',)).fetchone()[0]
    return URLSafeTimedSerializer(secret, salt='vod-media-v1')


def vod_media_link(url, signer, base=''):
    return base + '/vod/media/' + signer.dumps({'url': url})


def vod_media_fetch(url):
    global VOD_MEDIA_CACHE_BYTES
    with VOD_MEDIA_LOCK:
        if url in VOD_MEDIA_CACHE:
            VOD_MEDIA_CACHE.move_to_end(url)
            return VOD_MEDIA_CACHE[url]
        future = VOD_MEDIA_PENDING.get(url)
        if future is None:
            future = VOD_MEDIA_IO.submit(fetch, url, 32_000_000, None,
                                         {'User-Agent': 'Mozilla/5.0'}, 12)
            VOD_MEDIA_PENDING[url] = future
            def complete(task, key=url):
                global VOD_MEDIA_CACHE_BYTES
                try:
                    result = task.result()
                    with VOD_MEDIA_LOCK:
                        VOD_MEDIA_CACHE[key] = result
                        VOD_MEDIA_CACHE_BYTES += len(result[1])
                        VOD_MEDIA_CACHE.move_to_end(key)
                        while VOD_MEDIA_CACHE and (len(VOD_MEDIA_CACHE) > 512 or
                                                   VOD_MEDIA_CACHE_BYTES > VOD_MEDIA_CACHE_LIMIT):
                            _, old = VOD_MEDIA_CACHE.popitem(last=False)
                            VOD_MEDIA_CACHE_BYTES -= len(old[1])
                except Exception:
                    pass
                finally:
                    with VOD_MEDIA_LOCK:
                        VOD_MEDIA_PENDING.pop(key, None)
            future.add_done_callback(complete)
    current, body = future.result(timeout=20)
    return current, body


def vod_media_prefetch(playlist, current, signer, base='', limit=3):
    if not playlist:
        return
    lines = playlist.decode('utf-8-sig', 'replace').splitlines()
    refs = [urljoin(current, line.strip()) for line in lines
            if line.strip() and not line.startswith('#')][:limit]
    for url in refs:
        try:
            vod_media_fetch(url)
        except Exception:
            pass


def vod_media_response(url, signer, base=''):
    current, body = vod_media_fetch(url)
    if body.lstrip(b'\xef\xbb\xbf\r\n ').startswith(b'#EXTM3U'):
        lines = []
        refs = []
        for line in body.decode('utf-8-sig').splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith('#'):
                ref = urljoin(current, stripped)
                refs.append(ref)
                line = vod_media_link(ref, signer, base)
            else:
                line = re.sub(r'URI="([^"]+)"',
                              lambda match: 'URI="' + vod_media_link(urljoin(current, match[1]), signer, base) + '"', line)
            lines.append(line)
        for index, ref in enumerate(refs):
            VOD_MEDIA_NEXT[ref] = refs[index + 1:index + 4]
        VOD_MEDIA_IO.submit(vod_media_prefetch, body, current, signer, base)
        response = Response('\n'.join(lines) + '\n', mimetype='application/vnd.apple.mpegurl')
    else:
        following = VOD_MEDIA_NEXT.get(url) or VOD_MEDIA_NEXT.get(current) or []
        for ref in following:
            VOD_MEDIA_IO.submit(vod_media_fetch, ref)
        response = Response(body, mimetype='video/mp2t' if urlsplit(current).path.lower().endswith('.ts')
                            else 'application/octet-stream')
    response.headers['Cache-Control'] = 'public,max-age=600'
    return response


@app.get('/vod/media/<token>')
def vod_media(token):
    try:
        item = vod_media_signer().loads(token, max_age=21600)
        url = item['url']
        if urlsplit(url).scheme not in ('http', 'https'):
            abort(403)
        return vod_media_response(url, vod_media_signer(), request.host_url.rstrip('/'))
    except BadSignature:
        abort(403)
    except Exception:
        abort(502)


def sports_signer():
    # Shared across processes/restarts; only signs server-discovered media references.
    with db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS internal_keys (name TEXT PRIMARY KEY, value TEXT)')
        conn.execute('INSERT OR IGNORE INTO internal_keys VALUES (?,?)', ('sports-media', os.urandom(32).hex()))
        secret = conn.execute('SELECT value FROM internal_keys WHERE name=?', ('sports-media',)).fetchone()[0]
    return URLSafeTimedSerializer(secret, salt='sports-media-v1')


def sports_media_response(url, referer, signer, min_height=0):
    current, body = fetch(url, limit=20_000_000, headers={'Referer': referer, 'Origin': referer.rstrip('/')})
    if body.lstrip(b'\xef\xbb\xbf\r\n ').startswith(b'#EXTM3U'):
        if min_height:
            from .core import filter_hls_quality
            config = settings()
            body = filter_hls_quality(body, min_height, config.get('sports_min_fps', 20), config.get('sports_min_kbps', 300))
        def link(value):
            token = signer.dumps({'url': urljoin(current, value), 'referer': referer, 'min_height': min_height})
            return absolute('/sports/media/' + token, request_base())
        lines = []
        for line in body.decode('utf-8-sig').splitlines():
            if line.strip() and not line.startswith('#'):
                line = link(line.strip())
            else:
                line = re.sub(r'URI="([^"]+)"', lambda match: 'URI="' + link(match[1]) + '"', line)
            lines.append(line)
        response = Response('\n'.join(lines) + '\n', mimetype='application/vnd.apple.mpegurl')
    else:
        response = Response(body, mimetype='application/octet-stream')
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/sports/media/<token>')
def sports_media(token):
    try:
        signer = sports_signer()
        item = signer.loads(token, max_age=21600)
        return sports_media_response(item['url'], item['referer'], signer, max(item.get('min_height', 0), settings().get('sports_min_height', 720)))
    except BadSignature:
        abort(403)
    except Exception:
        abort(502)


SPORT_RESOLVED = {}


@app.get('/sports/<key>.m3u8')
def sports_route(key):
    from .sports import resolve, BASES, same_fixture, rejection, quality_reason
    manifest = read('sports.json', {})
    if manifest.get('published', 0) < time.time() - 3900:
        abort(404)
    path = '/sports/' + key + '.m3u8'
    choices = next((links for _, _, links in manifest.get('rows', []) if path in links), [])
    if not choices and key not in manifest.get('routes', {}):
        old = manifest.get('aliases', {}).get(key, {})
        if old.get('expires', 0) > time.time():
            for _, _, links in manifest.get('rows', []):
                current = manifest['routes'].get(links[0].rsplit('/', 1)[-1].split('.')[0], {})
                if all(field in current for field in ('home', 'away', 'start')) and same_fixture(old | {'league': ''}, current | {'league': ''}):
                    choices = links
                    break
        if not choices:
            abort(404)
    # Keep the selected line first; if its session fails try same-fixture alternatives only.
    alternatives = [key] + [url.rsplit('/', 1)[-1].removesuffix('.m3u8') for url in choices if url != path]
    for selected in alternatives:
        spec = manifest['routes'].get(selected)
        if not spec:
            continue
        try:
            if all(field in spec for field in ('source', 'id', 'line', 'start')) and rejection(spec):
                continue
            if quality_reason(spec, settings()):
                continue
            cached = SPORT_RESOLVED.get(selected)
            fresh = cached and cached[0] > time.time() - 15
            try:
                url = cached[1] if fresh else resolve(spec)
                if spec.get('variant_url') and not fresh:
                    from .core import select_play_variant
                    url = select_play_variant(url, spec['height'], spec.get('fps', 0), {'Referer': spec.get('referer', '')}, min_height=settings().get('sports_min_height', 720))
            except Exception:
                # The signed CDN URL from the last successful build often stays alive after
                # the source API marks the match finished or drops RESOLUTION from its master.
                url = spec.get('variant_url') or spec.get('resolved') or ''
                if not url:
                    raise
            SPORT_RESOLVED[selected] = (time.time(), url)
            if len(SPORT_RESOLVED) > 1000:
                for old in list(SPORT_RESOLVED):
                    if SPORT_RESOLVED[old][0] < time.time() - 30:
                        SPORT_RESOLVED.pop(old, None)
            if spec.get('proxy') or spec.get('adaptive_note') or (spec.get('variant_checks') and 'variant_url' in spec and not spec['variant_url']):
                return sports_media_response(url, spec.get('referer') or BASES[spec['source']] + '/', sports_signer(), settings().get('sports_min_height', 720))
            response = redirect(url, 302)
            response.headers['Cache-Control'] = 'no-store'
            return response
        except Exception:
            continue
    abort(502)


def cms_read(args):
    base, params = args[:2]
    timeout = args[2] if len(args) > 2 else 7
    try:
        return json_fetch(cms_url(base, **params), timeout=timeout).get('list', [])
    except Exception:
        return []


def search_sources(sources, health, limit=12):
    """One representative per host, fastest first, to bound search fan-out."""
    chosen, seen = [], set()
    for base in sorted(sources, key=lambda url: health.get(url, {}).get('平均起播探测秒', 99)):
        host = urlsplit(base).hostname or ''
        if host in seen:
            continue
        seen.add(host)
        chosen.append(base)
        if len(chosen) >= limit:
            break
    return chosen


def cache_vod_rows(conn, base, items):
    conn.execute('CREATE TABLE IF NOT EXISTS vod_detail_cache (base TEXT, ref TEXT, item TEXT, checked REAL, PRIMARY KEY(base,ref))')
    conn.executemany('INSERT OR REPLACE INTO vod_detail_cache VALUES (?,?,?,?)', [
        (base, str(item['vod_id']), json.dumps(item), time.time()) for item in items
        if isinstance(item, dict) and item.get('vod_id') is not None and item.get('vod_play_url')])


def route_health_map():
    try:
        with db() as conn:
            return {host: (latency, failures) for host, latency, failures in
                    conn.execute('SELECT host,latency,failures FROM vod_route_health')}
    except Exception:
        return {}


def route_health_score(item, health):
    hosts = {urlsplit(url).hostname or ''
             for episodes in playback_routes(item) for _, url in episodes}
    scores = []
    for host in hosts:
        latency, failures = health.get(host, (8, 0))
        scores.append(float(latency) + int(failures) * 4)
    return min(scores, default=8)


def pending_vod_task(key, executor, callback):
    with VOD_PENDING_LOCK:
        future = VOD_PENDING.get(key)
        if future is None or future.done():
            future = executor.submit(callback)
            VOD_PENDING[key] = future
    def finished(done):
        with VOD_PENDING_LOCK:
            if VOD_PENDING.get(key) is done:
                VOD_PENDING.pop(key, None)
    future.add_done_callback(finished)
    return future


def cached_vod_details(references, budget=6):
    """Return fresh playable details; refresh cached signed URLs before playback."""
    cached, futures = {}, {}
    now = time.time()
    with db() as conn:
        cache_vod_rows(conn, '', [])
        for base, ref in references:
            row = conn.execute('SELECT item,checked FROM vod_detail_cache WHERE base=? AND ref=?', (base, ref)).fetchone()
            if row and row[1] > now - 1800:
                cached[(base, ref)] = (json.loads(row[0]), row[1])
    for base, ref in references:
        key = (base, ref)
        if key in cached:
            continue
        def refresh(base=base, ref=ref):
            rows = cms_read((base, {'ac': 'detail', 'ids': ref}))
            rows = [row for row in rows if isinstance(row, dict) and str(row.get('vod_id')) == ref]
            with db() as conn:
                cache_vod_rows(conn, base, rows)
            return rows
        futures[key] = pending_vod_task(('detail', base, ref), VOD_IO, refresh)
    if futures:
        wait(futures.values(), timeout=budget)
    entries = []
    for key in references:
        key = tuple(key)
        future = futures.get(key)
        fresh = []
        if future and future.done():
            try:
                fresh = future.result()
            except Exception:
                pass
        if fresh:
            entries.extend(fresh)
        elif key in cached:
            entries.append(cached[key][0])
    if not entries:
        # Cold old bookmarks have no cached search response: allow one source to finish.
        remaining = [future for future in futures.values() if not future.done()]
        if remaining:
            completed, _ = wait(remaining, timeout=5, return_when=FIRST_COMPLETED)
            for future in completed:
                try:
                    entries.extend(future.result())
                except Exception:
                    pass
    return entries


def expand_short_details(item_id, sources, original):
    with ThreadPoolExecutor(max_workers=max(1, min(12, len(sources)))) as pool:
        alternatives = list(pool.map(cms_read, [(base, {'ac': 'detail', 'wd': original['vod_name']}) for base in sources]))
    entries, extra_refs = [], []
    with db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for base, listing in zip(sources, alternatives):
            for item in listing:
                if isinstance(item, dict) and item.get('vod_id') is not None and matching_short_series(original, item):
                    entries.append(item)
                    extra_refs.append((base, str(item['vod_id'])))
                    cache_vod_rows(conn, base, [item])
        previous = conn.execute('SELECT items FROM vod_index WHERE id=?', (item_id,)).fetchone()
        retained = [tuple(ref) for ref in json.loads(previous[0])] if previous else []
        conn.execute('INSERT OR REPLACE INTO vod_index VALUES (?,?)',
                     (item_id, json.dumps(list(dict.fromkeys(retained + extra_refs)))))
        conn.execute('INSERT OR REPLACE INTO vod_expansion VALUES (?,?)', (item_id, time.time()))
    return entries


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:16]


@app.get('/vod')
@app.get('/vod/yingshicang', defaults={'verified_home': True})
@app.get('/vod/yingshicang/short', defaults={'short_home': True})
@app.get('/vod/source/<source_key>')
def vod(source_key=None, verified_home=False, short_home=False):
    catalog = read('catalog.json', EMPTY)
    all_sources = list(published_vod_sources(catalog))
    sources = all_sources
    if source_key:
        sources = [url for url in all_sources if digest(url) == source_key]
        if not sources:
            return {'class': [], 'list': []}
    direct = defaultdict(list)
    for title, url in ([] if source_key else catalog.get('vod_links', [])):
        direct[title].append(url)
    direct_by_id = {'file-' + digest(title): (title, links) for title, links in direct.items()}
    keyword = request.args.get('wd', '')[:120]
    ids = request.args.get('ids', '')[:1500]
    section = 'short' if short_home else request.args.get('t', 'featured')
    short_mode = request.args.get('t', 'short_episodes') if short_home else ''
    try:
        filters = json.loads(request.args.get('f', request.args.get('ext', '{}'))[:2048])
    except ValueError:
        filters = {}
    if not isinstance(filters, dict):
        filters = {}
    year = request.args.get('year', filters.get('year', ''))
    genre = request.args.get('genre', filters.get('genre', ''))
    year = year if year in YEARS else ''
    genre = genre if genre in GENRES else ''
    try:
        page = max(1, min(100, int(request.args.get('pg', '1'))))
    except ValueError:
        abort(400)
    cache_key = digest('|'.join([keyword, str(page), section, year, genre, source_key or '',
                                 ','.join(sources), str(verified_home), str(short_home)]))
    if keyword:
        with db() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS vod_search_cache (key TEXT PRIMARY KEY, checked REAL, payload TEXT)')
            cached = conn.execute('SELECT checked,payload FROM vod_search_cache WHERE key=?', (cache_key,)).fetchone()
        if cached and cached[0] > time.time() - 600:
            return json.loads(cached[1])
    base_url = request.host_url.rstrip('/')
    def item_details(item_id):
        if item_id in direct_by_id:
            title, links = direct_by_id[item_id]
            return {'vod_id': item_id, 'vod_name': title,
                              'vod_play_from': '$$$'.join(f'线路{i}' for i in range(1, len(links) + 1)),
                              'vod_play_url': '$$$'.join('播放$' + link for link in links)}
        try:
            with db() as conn:
                references = conn.execute('SELECT items FROM vod_index WHERE id=?', (item_id,)).fetchone()
        except Exception:
            references = None
        allowed = set(sources)
        if not references:
            return None
        references = [(base, ref) for base, ref in json.loads(references[0]) if base in allowed]
        health = catalog.get('vod_health', {})
        references.sort(key=lambda pair: health.get(pair[0], {}).get('平均起播探测秒', 99))
        entries = cached_vod_details(references)
        route_health = route_health_map()
        entries.sort(key=lambda item: route_health_score(item, route_health))
        if not entries:
            return None
        if category(entries[0]) == 'short' and not any(short_episode_count(item) > 1 for item in entries):
            with db() as conn:
                conn.execute('CREATE TABLE IF NOT EXISTS vod_expansion (id TEXT PRIMARY KEY, checked REAL)')
                checked = conn.execute('SELECT checked FROM vod_expansion WHERE id=?', (item_id,)).fetchone()
            if not checked or checked[0] < time.time() - 21600:
                # Slow alternative sources continue in the background, without holding the TV UI.
                original = entries[0]
                future = pending_vod_task(('expand', item_id), VOD_EXPANSIONS,
                                          lambda: expand_short_details(item_id, sources, original))
                try:
                    entries.extend(future.result(timeout=2))
                except Exception:
                    pass
        representative = max(entries, key=lambda item: short_episode_count(item) > 1) if category(entries[0]) == 'short' else entries[0]
        result = representative | {'vod_id': item_id} | aggregate_playback(entries, route_health)
        if settings().get('vod_hls_proxy', False):
            signer = vod_media_signer()
            base = base_url
            groups = []
            for group in result['vod_play_url'].split('$$$'):
                episodes = []
                for episode in group.split('#'):
                    label, separator, url = episode.partition('$')
                    if separator and url.startswith(('http://', 'https://')):
                        url = vod_media_link(url, signer, base)
                    episodes.append(label + separator + url)
                groups.append('#'.join(episodes))
            result['vod_play_url'] = '$$$'.join(groups)
        return short_presentation(result)
    if ids:
        requested = list(dict.fromkeys(key for key in ids.split(',') if key))[:12]
        with ThreadPoolExecutor(max_workers=4) as pool:
            return {'list': [item for item in pool.map(item_details, requested) if item]}
    params = {'ac': 'detail' if keyword else 'list', 'pg': page}
    if keyword:
        params['wd'] = keyword
    category_map = catalog.get('vod_categories', {})
    last_page = 0
    featured_mode = section == 'featured' and page == 1 and not keyword and not (year or genre)
    recommended = catalog.get('vod_featured', {}) if featured_mode else {}
    if keyword:
        budget = max(1, float(settings().get('vod_search_seconds', 4)))
        health = catalog.get('vod_health', {})
        ranked = search_sources(sources, health)
        pool = ThreadPoolExecutor(max_workers=max(1, min(16, len(ranked))))
        futures = {pool.submit(cms_read, (base, params, max(2, budget + 1))): base for base in ranked}
        done, pending = wait(futures, timeout=budget)
        if not done and pending:
            done, _ = wait(pending, timeout=2, return_when=FIRST_COMPLETED)
        pages_by_source = {}
        for future in done:
            if future.cancelled():
                continue
            try:
                pages_by_source[futures[future]] = future.result()
            except Exception:
                pages_by_source[futures[future]] = []
        for future in pending:
            future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
        pages = [pages_by_source.get(base, []) for base in sources]
    elif featured_mode and any(recommended.get(base) for base in sources):
        pages = [recommended.get(base, []) for base in sources]
    elif section in BROWSE_SECTIONS and any(category_map.get(base, {}).get(section) for base in sources):
        def load_section(base):
            categories = category_map.get(base, {}).get(section, [])
            cached = catalog.get('vod_sections', {}).get(base, {}).get(section, {})
            if cached.get('list') and page == 1 and not keyword:
                return cached['list'], cached['pages']
            return cms_section(base, categories, page, keyword)
        pool = ThreadPoolExecutor(max_workers=12)
        try:
            futures = {pool.submit(load_section, base): base for base in sources}
            done, pending = wait(futures, timeout=8)
            for future in pending:
                future.cancel()
            results = [(futures[future], *future.result()) for future in done
                       if future.done() and not future.cancelled() and future.exception() is None]
            results.sort(key=lambda row: sources.index(row[0]))
            results = [row[1:] for row in results]
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        pages = [items for items, _ in results]
        last_page = max((count for _, count in results), default=0)
    elif page == 1 and not keyword and catalog.get('vod_home'):
        pages = [catalog['vod_home'].get(base, []) for base in sources]
    else:
        with ThreadPoolExecutor(max_workers=8) as pool:
            pages = list(pool.map(cms_read, [(base, params) for base in sources]))
    grouped = {}
    for base, items in zip(sources, pages):
        if verified_home and featured_mode and not any(recommended.get(source) for source in sources):
            measured = catalog.get('vod_health', {}).get(base, {}).get('通过节目编号')
            if measured is not None:
                items = [item for item in items if str(item.get('vod_id')) in measured]
        for item in items[:30]:
            if not isinstance(item, dict) or not item.get('vod_name') or item.get('vod_id') is None:
                continue
            if not content_allowed(item):
                continue
            if section in SECTIONS and section != 'featured' and category(item) != section:
                continue
            if short_home and not keyword:
                count = short_episode_count(item)
                if short_mode == 'short_compilations':
                    if count != 1:
                        continue
                elif count <= 1:
                    continue
            if year and str(item.get('vod_year') or '') != year:
                continue
            if genre and genre not in ' '.join(str(item.get(key) or '') for key in ('type_name', 'vod_class')):
                continue
            title = ' '.join(unicodedata.normalize('NFKC', str(item['vod_name'])).casefold().split())
            if featured_mode:
                identity = '|'.join((normalized_title(item['vod_name']), str(item.get('vod_year') or '').strip()))
            else:
                identity = '|'.join((title, str(item.get('vod_year') or '').strip(), category(item)))
                if not item.get('vod_year'):
                    identity += '|' + base
            key = digest(identity if not source_key else source_key + "|" + identity)
            entry, references = grouped.setdefault(key, (item, []))
            references.append((base, str(item['vod_id'])))
            if category(item) == 'short' and short_episode_count(item) > 1 and short_episode_count(entry) <= 1:
                grouped[key] = (item, references)
    with db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS vod_index (id TEXT PRIMARY KEY, items TEXT)')
        # A homepage refresh must not erase alternate providers found by a search.
        conn.execute('BEGIN IMMEDIATE')
        for base, items in zip(sources, pages):
            cache_vod_rows(conn, base, items)
        for key, (_, refs) in grouped.items():
            previous = conn.execute('SELECT items FROM vod_index WHERE id=?', (key,)).fetchone()
            retained = [tuple(ref) for ref in json.loads(previous[0])] if previous else []
            combined = list(dict.fromkeys(retained + refs))
            conn.execute('INSERT OR REPLACE INTO vod_index VALUES (?,?)', (key, json.dumps(combined)))
    output = [{k: v for k, v in short_presentation(item).items() if k not in ('vod_play_url', 'vod_play_from')} | {'vod_id': key}
              for key, (item, _) in grouped.items()]
    if page == 1 and section in ('featured', 'other') and not (year or genre):
        output += [{'vod_id': key, 'vod_name': title} for key, (title, _) in direct_by_id.items()
                   if keyword.casefold() in title.casefold()]
    if section == 'variety':
        output.sort(key=mainland_variety, reverse=True)
    if section == 'short':
        output.sort(key=lambda item: short_episode_count(grouped[item['vod_id']][0]) <= 1)
    if featured_mode and recommended:
        order = {name: index for index, name in enumerate(BROWSE_SECTIONS)}
        output.sort(key=lambda item: (order.get(category(item), len(order)),
                                      -hot_score(grouped[item['vod_id']][0],
                                                 len({base for base, _ in grouped[item['vod_id']][1]}))))
    elif section == 'featured' and not keyword:
        def recommendation(item):
            try:
                score = float(item.get('vod_score') or 0)
            except (ValueError, TypeError):
                score = 0
            return (score, str(item.get('vod_year') or ''), str(item.get('vod_time') or ''))
        output.sort(key=recommendation, reverse=True)
    menu = {'short_episodes': '分集短剧', 'short_compilations': '全集合集'} if short_home else SECTIONS
    if verified_home:
        menu = {key: label for key, label in menu.items() if key != 'short'}
    classes = [{'type_id': key, 'type_name': label} for key, label in menu.items()]
    facets = [
        {'key': key, 'name': label, 'value': [{'n': '全部', 'v': ''}] + [{'n': item, 'v': item} for item in values]}
        for key, label, values in [('year', '年份', YEARS), ('genre', '题材', GENRES)]
    ]
    result = {'code': 1, 'page': page, 'pagecount': max(page, min(100, last_page)) if last_page else page + bool(sources and output), 'limit': len(output),
              'total': len(output), 'list': output, 'class': classes,
              'filters': {} if short_home else {key: facets for key in menu if key != 'other'}}
    if keyword and result['list']:
        with db() as conn:
            conn.execute('INSERT OR REPLACE INTO vod_search_cache VALUES (?,?,?)',
                         (cache_key, time.time(), json.dumps(result, ensure_ascii=False)))
    return result


FIELDS = [          ('line_limit', '每台线路上限', 1, 8), ('channel_limit', '频道上限', 10, 1000),
          ('live_max_height', '直播最高清晰度（1080稳定，2160含4K）', 720, 2160),
          ('sports_min_height', '体育最低视频高度（建议720，最低480）', 480, 2160),
          ('sports_min_fps', '体育最低帧率（0关闭）', 0, 60), ('sports_min_kbps', '体育最低估计码率kbps（0关闭）', 0, 3000),
          ('sports_line_limit', '每场赛事线路上限', 1, 12), ('sports_event_limit', '赛事数量上限', 10, 300),
          ('vod_plugin_limit', '发布插件站点上限', 1, 200),
          ('vod_search_seconds', '点播搜索等待秒数', 2, 12),
          ('vod_hls_proxy', '点播 HLS 本地代理（0关闭/1开启）', 0, 1),
          ('byte_limit', '订阅目标字节', 10000, 1000000), ('search_minutes', '每轮搜源分钟', 1, 30),
          ('search_queries', '每轮查询数', 1, 30), ('search_pages', '每轮抓取页面', 1, 100),
          ('tokens_run', '每轮 Token 预算', 0, 100000), ('tokens_day', '每日 Token 预算', 0, 300000),
          ('log_days', '详细日志保留天数', 1, 90)]


@app.template_filter('safe_host')
def safe_host(url):
    return urlsplit(url).hostname or ''


@app.before_request
def restrict_admin():
    if request.path == '/' or request.path.startswith('/admin'):
        if not ADMIN:
            abort(404)
        if request.method == 'POST' and request.headers.get('Origin') not in (None, request.host_url.rstrip('/')):
            abort(403)


@app.get('/')
def dashboard():
    with db() as conn:
        sources = conn.execute("""
            SELECT s.id,s.kind,CASE WHEN s.kind IN ('file','vod_file') THEN '(上传文件)' ELSE s.value END,
                   s.origin,s.enabled,datetime(h.checked,'unixepoch','+8 hours'),h.report,
                   datetime(v.last_pass,'unixepoch','+8 hours')
            FROM sources s LEFT JOIN source_health h ON h.source_id=s.id
            LEFT JOIN verified_sources v ON v.source_id=s.id ORDER BY s.id DESC
        """).fetchall()
        logs = conn.execute("SELECT kind,query,status,datetime(created,'unixepoch','+8 hours'),round(finished-started,1),report FROM jobs ORDER BY id DESC LIMIT 80").fetchall()
        summaries = conn.execute('SELECT day,value FROM summaries ORDER BY day DESC LIMIT 90').fetchall()
    catalog = read('catalog.json', EMPTY)
    groups = {'live': [], 'vod': []}
    health_by_id = {}
    for source_id, kind, value, origin, enabled, checked, health, last_pass in sources:
        label = value if kind in ('file', 'vod_file') else safe_host(value)
        if kind == 'vod_config':
            label += urlsplit(value).path
        health_by_id[source_id] = json.loads(health or '{}')
        groups['vod' if kind.startswith('vod') else 'live'].append((source_id, kind, label, origin, enabled, checked, health_by_id[source_id], last_pass))
    return render_template("dashboard.html", sources=groups,
                                  logs=[(*row[:-1], json.loads(row[-1]) if row[-1] else None) for row in logs],
                                  health_by_id=health_by_id, summaries=summaries, config=settings(), fields=FIELDS,
                                  channels=catalog['live'], vod_count=len(catalog['vod']),
                                  verified_count=sum(bool(row[-1]) and bool(row[4]) for entries in groups.values() for row in entries),
                                  events=read('sports.json', {}).get('rows', []),
                                  sports_routes=read('sports.json', {}).get('routes', {}),
                                  publication_review=read('catalog-review.json', {}),
                                  line_feedback={k: v for k, v in read('line-feedback.json', {}).items() if v.get('expires', 0) > time.time()},
                                  labels={'search':'搜源','update':'更新','probe':'测活','vod_update':'更新点播','live_update':'电视台测活','source_probe':'单源测活','publish_live':'手动生成直播','plugin_probe':'红果测活','plugin_scan':'插件全量测活','sports':'体育赛事'})




@app.route('/admin/lineup', methods=['GET', 'POST'])
def manual_lineup():
    catalog = read('catalog.json', EMPTY)
    config = settings()
    filters = channel_filters()
    filter_keys = filtered_keys(filters)
    rows = candidate_rows(catalog)
    preference = catalog.get('live_preference', {})
    selected = preference.get('selected', [])
    excluded = preference.get('excluded', [])
    groups = preference.get('groups', {}) if isinstance(preference.get('groups', {}), dict) else {}
    published_keys = {row_key(row) for row in catalog['live']}
    by_key = {row_key(row): row for row in rows}
    by_key.update({row_key(row): row for row in catalog['live'] if row_key(row) not in by_key})
    for entry in filters.get('channels', []):
        by_key.setdefault(entry['key'], {'name': entry.get('name', entry['key']), 'group': '已过滤', 'lines': []})
    keys = dict.fromkeys(list(by_key) + selected + excluded)
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'reset':
            new_preference = {'selected': [], 'excluded': sorted(filter_keys), 'groups': {},
                              'manual_order': False, 'order': []}
        elif action == 'unfilter':
            targets = set(request.form.getlist('key')) & filter_keys
            remove_channel_filters(targets)
            new_preference = {**preference, 'excluded': [key for key in excluded if key not in targets]}
            new_preference.pop('fill', None)
        else:
            omit = (set(request.form.getlist('excluded')) | filter_keys) & keys.keys()
            add_channel_filters(omit, by_key)
            picked = [key for key in dict.fromkeys(request.form.getlist('selected'))
                      if key in keys and key not in omit]
            order = list(dict.fromkeys(key for key in request.form.getlist('order') if key in keys))
            picked_set = set(picked)
            submitted = dict(zip(request.form.getlist('group_key'), request.form.getlist('group_value')))
            new_groups = {**groups, **{key: value.strip()[:40] for key, value in submitted.items()
                                       if key in keys and value.strip()}}
            for key in omit:
                new_groups.pop(key, None)
            existing_names = preference.get('group_names', [])
            if not isinstance(existing_names, list):
                existing_names = []
            submitted_names = [value.strip()[:40] for value in request.form.getlist('group_name') if value.strip()]
            group_names = list(dict.fromkeys(existing_names + submitted_names + list(new_groups.values())))
            new_preference = {'selected': [key for key in dict.fromkeys(order + picked) if key in picked_set],
                              'excluded': [key for key in keys if key in omit], 'order': order,
                              'manual_order': request.form.get('manual_order') == '1',
                              'groups': new_groups, 'group_names': group_names}
        enqueue('publish_live', json.dumps(new_preference, ensure_ascii=False))
        return redirect('/admin/lineup', 303)
    defaults = sorted(by_key, key=lambda key: channel_sort_key(by_key[key]))
    order = dict.fromkeys((preference.get('order', []) if preference.get('manual_order') else []) + defaults)
    positions = {key: index for index, key in enumerate(defaults)}
    display = []
    for key in order:
        row = by_key.get(key)
        if not row:
            continue
        alive = len([line for line in row.get('lines', []) if not line.get('failures', 0)])
        filtered = key in filter_keys or channel_blocked(row, config, filters)
        if not alive and not filtered:
            continue
        display.append({'key': key, 'name': row.get('name', key),
                        'group': groups.get(key, row.get('group', '暂不可用')),
                        'count': alive, 'included': key in published_keys, 'chinese': chinese_channel(row),
                        'excluded': key in excluded or filtered, 'filtered': filtered,
                        'alive': bool(alive), 'default_order': positions.get(key, 99999)})
    with db() as conn:
        job = conn.execute("SELECT status,report FROM jobs WHERE kind='publish_live' ORDER BY id DESC LIMIT 1").fetchone()
    if job:
        status = {'queued': '排队中', 'running': '生成中', 'done': '已完成', 'failed': '失败'}.get(job[0], job[0])
        report = json.loads(job[1] or '{}')
        job = status, '，'.join(f'{label} {value}' for label, value in report.items())
    group_options = sorted({row.get('group', '') for row in by_key.values() if row.get('group', '')} | set(groups.values()))
    saved_names = preference.get('group_names', [])
    if not isinstance(saved_names, list):
        saved_names = []
    group_names = list(dict.fromkeys([name for name in saved_names if isinstance(name, str) and name.strip()]
                                     + group_options))
    sports_manifest = read('sports.json', {})
    sports_routes = sports_manifest.get('routes', {})
    sports_rows = []
    for group, title, links in sports_manifest.get('rows', []):
        specs = [sports_routes.get(link.rsplit('/', 1)[-1].split('.')[0], {}) for link in links]
        specs = [spec for spec in specs if spec]
        if not specs:
            continue
        latencies = [spec['latency'] for spec in specs if isinstance(spec.get('latency'), (int, float))]
        speeds = [spec['mbps'] for spec in specs if isinstance(spec.get('mbps'), (int, float))]
        heights = sorted({int(spec['height']) for spec in specs if spec.get('height')})
        start = specs[0].get('start', 0)
        sports_rows.append({'group': group, 'name': title, 'count': len(links),
                            'sources': ' / '.join(dict.fromkeys(spec.get('source', '') for spec in specs if spec.get('source'))),
                            'latency': min(latencies) if latencies else '—',
                            'mbps': max(speeds) if speeds else '—',
                            'quality': (' / '.join(f'{height}p' for height in reversed(heights))) if heights else '—',
                            'start': time.strftime('%H:%M', time.localtime(start)) if start else '—'})
    return render_template("lineup.html", rows=display, published=len(catalog['live']),
                                  candidate_count=len(healthy_rows(rows, config, filters)),
                                  limit=config['channel_limit'], job=job,
                                  group_options=group_options, group_names=group_names,
                                  sports_rows=sports_rows,
                                  manual_order=preference.get('manual_order', False),
                                  live_progress=read('live-progress.json', {}),
                                  unavailable_count=len(published_keys - {row['key'] for row in display if row['included']}),
                                  available_count=sum(row['alive'] and not row['included'] and not row['filtered'] for row in display),
                                  filtered_count=sum(row['filtered'] for row in display),
                                  filter_entries=filters.get('channels', []),
                                  block_keywords=config.get('channel_block_keywords', []))


@app.get('/admin/live-progress')
def live_progress():
    return read('live-progress.json', {})


@app.post('/admin/job')
def job():
    kind = request.form.get('kind')
    if kind not in ('search', 'update', 'probe', 'sports', 'vod_update', 'live_update', 'plugin_scan'):
        abort(400)
    enqueue(kind, request.form.get('query', '').strip()[:128] if kind == 'search' else '')
    return redirect('/', 303)


@app.post('/admin/line-feedback')
def line_feedback():
    from .review import record
    catalog = read('catalog.json', EMPTY)
    sports = read('sports.json', {})
    allowed = {line['url'] for row in catalog['live'] for line in row['lines']}
    allowed.update(link for _, _, links in sports.get('rows', []) for link in links)
    url, reason = request.form.get('url'), request.form.get('reason')
    if url not in allowed or reason not in ('马赛克/清晰度不足', '画面与标题不符', '不能播放/卡顿'):
        abort(400)
    record(url, reason)
    return redirect('/#published', 303)


@app.post('/admin/approve-catalog')
def approve_catalog():
    from .store import publish
    pending = read('catalog-review.json', {})
    if str(pending.get('created')) != request.form.get('version') or not pending.get('candidate') or pending.get('created', 0) < time.time() - 3600:
        abort(409)
    current = read('catalog.json', EMPTY)
    candidate = pending['candidate']
    for name in pending['held']:
        for key, value in candidate.items():
            if key == name or key.startswith(name + '_'):
                current[key] = value
    publish('catalog.json', current | {'published': time.time()})
    publish('catalog-review.json', {})
    return redirect('/', 303)


@app.post('/admin/undo-feedback')
def undo_feedback():
    from .store import publish
    entries = read('line-feedback.json', {})
    entries.pop(request.form.get('key', ''), None)
    publish('line-feedback.json', entries)
    return redirect('/#published', 303)


@app.post('/admin/source')
def add_source():
    kind = request.form.get('kind')
    value = request.form.get('url', '').strip()
    if kind in ('file', 'vod_file'):
        file = request.files.get('file')
        value = file.read().decode('utf-8-sig', 'replace') if file else ''
    elif kind not in ('live', 'vod', 'vod_config') or urlsplit(value).scheme not in ('http', 'https'):
        abort(400)
    if not value or (kind in ('file', 'vod_file') and len(value.splitlines()) > 5000):
        abort(400)
    with db() as conn:
        conn.execute('INSERT OR IGNORE INTO sources(kind,value,origin) VALUES (?,?,?)', (kind, value, '手工添加'))
    return redirect('/#vod-sources' if kind.startswith('vod') else '/#live-sources', 303)


def source_row(source_id):
    with db() as conn:
        row = conn.execute('SELECT kind,value FROM sources WHERE id=?', (source_id,)).fetchone()
    if row is None:
        abort(404)
    return row


def source_location(kind):
    return '/#vod-sources' if kind.startswith('vod') else '/#live-sources'


@app.route('/admin/source/<int:source_id>/edit', methods=['GET', 'POST'])
def edit_source(source_id):
    kind, value = source_row(source_id)
    is_file = kind in ('file', 'vod_file')
    if request.method == 'POST':
        replacement = request.form.get('value', '').strip()
        if not replacement or (is_file and len(replacement.splitlines()) > 5000):
            abort(400)
        if not is_file:
            try:
                parsed = urlsplit(replacement)
                if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username:
                    abort(400)
            except ValueError:
                abort(400)
        try:
            with db() as conn:
                result = conn.execute('UPDATE sources SET value=? WHERE id=? AND value=?',
                                      (replacement, source_id, value))
                if not result.rowcount:
                    abort(409, '来源已更新，请刷新后再编辑')
                if value != replacement:
                    conn.execute('DELETE FROM source_health WHERE source_id=?', (source_id,))
                    conn.execute('DELETE FROM verified_sources WHERE source_id=?', (source_id,))
        except sqlite3.IntegrityError:
            abort(409, '该来源已存在')
        return redirect(source_location(kind), 303)
    return render_template("edit-source.html", value=value, is_file=is_file, back=source_location(kind))



@app.post('/admin/source/<int:source_id>/probe')
def probe_source(source_id):
    kind, _ = source_row(source_id)
    enqueue('source_probe', str(source_id))
    return redirect(source_location(kind), 303)


@app.get('/admin/source/<int:source_id>/report')
def source_report(source_id):
    kind, value = source_row(source_id)
    with db() as conn:
        row = conn.execute('SELECT checked,report FROM source_health WHERE source_id=?', (source_id,)).fetchone()
    health = json.loads(row[1]) if row else {}
    entries = health.get('站点检查', [])
    def state(entry):
        result = entry.get('结果', '')
        return 'passed' if result == '五项检查通过' else 'filtered' if result.startswith('已过滤') else 'pending' if result.startswith('待运行') else 'failed'
    counts = {key: sum(state(entry) == key for entry in entries) for key in ('passed', 'filtered', 'pending', 'failed')}
    selected = request.args.get('state', '')
    if selected in counts:
        entries = [entry for entry in entries if state(entry) == selected]
    else:
        selected = ''
    return render_template('source-report.html', source_id=source_id, health=health,
                           entries=entries, counts=counts, selected=selected, back=source_location(kind),
                           source=safe_host(value) + urlsplit(value).path if kind not in ('file', 'vod_file') else '上传文件')


@app.get('/admin/verified')
def verified_sources():
    with db() as conn:
        rows = conn.execute("""SELECT s.id,s.kind,s.value,s.enabled,h.checked,h.report
                               FROM sources s LEFT JOIN source_health h ON h.source_id=s.id
                               WHERE s.kind LIKE 'vod%' ORDER BY s.id DESC""").fetchall()
    source_rows = [{'id': row[0], 'kind': row[1], 'value': row[2], 'enabled': row[3],
                    'checked': row[4], 'report': json.loads(row[5] or '{}')} for row in rows]
    blocklist = {'urls': (read('vod-source-blocklist.json', {}) or {}).get('urls') or [],
                 'manual_names': (read('plugin-blocklist.json', {}) or {}).get('manual_names') or []}
    passed, aggregates, summary, agg_map = build_source_report(read('catalog.json', EMPTY),
                                                                read('plugin-results.json', {}),
                                                                source_rows, blocklist)
    query = (request.args.get('q') or '').strip().casefold()
    view = request.args.get('view', 'passed')
    if view not in ('passed', 'published', 'all'):
        view = 'passed'
    sort = request.args.get('sort', 'consensus')
    if sort not in ('consensus', 'latency', 'name', 'checked'):
        sort = 'consensus'
    shown = passed
    if view == 'published':
        shown = [row for row in shown if row['published']]
    if query:
        shown = [row for row in shown if any(query in str(row[key] or '').casefold()
                 for key in ('name', 'api', 'host', 'type')) or
                 any(query in value.casefold() for value in row['warehouses'])]
    if sort == 'name':
        shown = sorted(shown, key=lambda row: row['name'])
    elif sort == 'checked':
        shown = sorted(shown, key=lambda row: float(row['checked'] or 0), reverse=True)
    elif sort == 'latency':
        shown = sorted(shown, key=lambda row: (row['latency'] is None, row['latency'] or 0, row['name']))
    else:
        shown = sorted(shown, key=lambda row: (-row['consensus'], row['latency'] is None,
                                               row['latency'] or 0, row['name']))
    agg_state = request.args.get('agg_state', 'all')
    if agg_state not in ('all', 'passed', 'failed'):
        agg_state = 'all'
    focus = request.args.get('agg', '')
    for agg in aggregates:
        entries = agg['entries']
        if agg_state == 'passed':
            entries = [row for row in entries if row['state'] == 'passed']
        elif agg_state == 'failed':
            entries = [row for row in entries if row['state'] == 'failed']
        agg['shown'] = entries if str(agg['id']) == focus else []
    return render_template('verified.html', passed=shown, aggregates=aggregates,
                           agg_map=agg_map, summary=summary, query=query, view=view, sort=sort,
                           agg_state=agg_state, focus=focus)


@app.get('/admin/verified/aggregate')
def verified_aggregate_detail():
    key = request.args.get('key', '')
    with db() as conn:
        rows = conn.execute("""SELECT s.id,s.kind,s.value,h.checked,h.report
                               FROM sources s LEFT JOIN source_health h ON h.source_id=s.id
                               WHERE s.kind LIKE 'vod%' ORDER BY s.id DESC""").fetchall()
    source_rows = [{'id': row[0], 'kind': row[1], 'value': row[2],
                    'checked': row[3], 'report': json.loads(row[4] or '{}')} for row in rows]
    blocklist = {'urls': (read('vod-source-blocklist.json', {}) or {}).get('urls') or [],
                 'manual_names': (read('plugin-blocklist.json', {}) or {}).get('manual_names') or []}
    _, _, _, agg_map = build_source_report(read('catalog.json', EMPTY),
                                           read('plugin-results.json', {}), source_rows, blocklist)
    agg = agg_map.get(key)
    if not agg:
        return '聚合源不存在或已无检测记录'
    state = request.args.get('state', 'all')
    entries = agg['entries']
    if state in ('passed', 'failed', 'blocked', 'filtered', 'pending'):
        entries = [row for row in entries if row['state'] == state]
    return render_template('verified-aggregate.html', agg=agg, entries=entries, state=state)


@app.get('/admin/plugins')
def plugin_report():
    from .plugin_health import diagnostics
    results = read('plugin-results.json', {})
    entries = results.get('records', [])
    diagnostic_counts = diagnostics(entries)
    states = {'passed': '三项通过', 'failed': '未通过', 'unsupported': '缺少运行环境',
              'timeout': '单站超时', 'budget': '总预算内未完成',
              'incompatible': '宿主接口或包装不兼容', 'unverified': '运行环境异常，未判定'}
    selected = request.args.get('state', '')
    counts = {key: sum(row.get('status') == key for row in entries) for key in states}
    if selected in states:
        entries = [row for row in entries if row.get('status') == selected]
    with db() as conn:
        job = conn.execute("SELECT status,report FROM jobs WHERE kind='plugin_scan' ORDER BY id DESC LIMIT 1").fetchone()
    progress = json.loads(job[1] or '{}') if job else {}
    return render_template('plugins.html', results=results, entries=entries, states=states, diagnostic_counts=diagnostic_counts,
                           jar_pilot=read('jar-pilot.json', {}),
                           selected=selected, counts=counts, progress=progress,
                           running=bool(job and job[0] in ('queued', 'running')), config=settings())


@app.post('/admin/source/<int:source_id>')
def toggle(source_id):
    with db() as conn:
        conn.execute('UPDATE sources SET enabled=1-enabled WHERE id=?', (source_id,))
    return redirect('/', 303)


@app.post('/admin/settings')
def save_settings():
    options = {'keywords': [word.strip()[:120] for word in request.form.get('keywords', '').splitlines() if word.strip()][:200]}
    current = settings()
    options['channel_block_keywords'] = [word.strip()[:120] for word in
                                         request.form.get('channel_block_keywords', '\n'.join(current['channel_block_keywords'])).splitlines()
                                         if word.strip()][:200]
    for key in ('vod_keep_keywords', 'vod_block_keywords'):
        options[key] = [word.strip()[:80] for word in request.form.get(key, '\n'.join(current[key])).splitlines()
                        if word.strip()][:200]
    try:
        for key, label, minimum, maximum in FIELDS:
            value = int(request.form.get(key, DEFAULTS[key]))
            if not minimum <= value <= maximum:
                abort(400)
            options[key] = value
    except ValueError:
        abort(400)
    with db() as conn:
        conn.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)', [(key, json.dumps(value)) for key, value in options.items()])
    return redirect('/', 303)




@app.get('/movies')
def movies():
    result = vod()
    section = request.args.get('t', 'featured')
    if section not in SECTIONS:
        section = 'featured'
    detail, playback = None, []
    if request.args.get('ids') and result['list']:
        detail = result['list'][0]
        for label, group in zip(detail.get('vod_play_from', '').split('$$$'),
                                detail.get('vod_play_url', '').split('$$$')):
            links = [item.split('$', 1) for item in group.split('#') if '$' in item]
            playback.append((label, [(name, url) for name, url in links if url.startswith(('http://', 'https://'))]))
    catalog = read('catalog.json', EMPTY)
    page = result.get('page', 1)
    return render_template("movies.html", items=result['list'], detail=detail, playback=playback,
                                  sections=SECTIONS, section=section, genres=GENRES, years=YEARS,
                                  year=request.args.get('year'), genre=request.args.get('genre'),
                                  keyword=request.args.get('wd', ''), admin=ADMIN, page=page,
                                  more=result.get('pagecount', 0) > page,
                                  has_sources=bool(catalog['vod'] or catalog.get('vod_links')))
