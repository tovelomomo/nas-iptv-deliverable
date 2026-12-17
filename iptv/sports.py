"""Public fixture feeds, independently adapted to the NAS publication pipeline."""
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit, parse_qsl, urlencode, urlunsplit
from zoneinfo import ZoneInfo

from .core import BALL, ball_session, json_fetch, probe, clean_title
from .quality import quality_key

BASES = {'球吧': BALL, '咖啡': 'https://kafeizhibo.cc', '豆包': 'https://www.doubaozhibo.com',
         '大米': 'https://damizhibo.com', '看球通': 'https://www.kqt600.com', 'So米': 'https://www.smzb138.com'}
APIS = {'看球通': 'https://aapi20.xbncs.com', 'So米': 'https://aapinew2.smzb666.com'}
BLOCK = re.compile(r'回放|重播|录播|录像|博彩|投注|美女|带货|电竞|游戏')


def api(source, path, **kwargs):
    host = APIS.get(source, BASES[source])
    if source in APIS:
        path += ('&' if '?' in path else '?') + 'channelId=3&platform=1'
    for attempt in range(2):
        try:
            root = json_fetch(host + path, headers={'Referer': BASES[source] + '/', 'Origin': BASES[source]}, timeout=10, **kwargs)
            break
        except Exception as error:
            if attempt or not re.search(r'网络请求失败|HTTP 50[234]', str(error)):
                raise
    if isinstance(root, dict) and (root.get('success') is False or root.get('code', 0) not in (0, 200)):
        raise ValueError('来源接口未成功')
    return root


def epoch(value):
    try:
        number = float(value)
        return number / 1000 if number > 1e12 else number
    except (ValueError, TypeError):
        try:
            return dt.datetime.fromisoformat(str(value).replace('Z', '+00:00')).replace(
                tzinfo=ZoneInfo('Asia/Shanghai') if not re.search(r'Z|[+-]\d\d:\d\d$', str(value)) else
                dt.datetime.fromisoformat(str(value).replace('Z', '+00:00')).tzinfo).timestamp()
        except ValueError:
            return 0


def canonical(value):
    value = unicodedata.normalize('NFKC', str(value)).casefold()
    # Preserve women / youth / reserve qualifiers; never use substring matching.
    return re.sub(r'[\s·•_.（）()\-]+', '', value).replace('女足', '女').replace('女篮', '女')


def same_fixture(first, second):
    def league(value):
        value = canonical(value)
        return {'阿根廷女子甲组联赛': '阿女甲', '阿根廷女子甲级联赛': '阿女甲', '阿根廷超级杯': '阿超杯'}.get(value, value)
    return (canonical(first['home']) == canonical(second['home']) and canonical(first['away']) == canonical(second['away'])
            and abs(first['start'] - second['start']) <= 900
            and (not first['league'] or not second['league'] or league(first['league']) == league(second['league'])))


def stream_identity(url):
    parts = urlsplit(url)
    # CDN authorization rotates without creating a new video signal. Keep other query semantics.
    return urlunsplit(parts._replace(query=urlencode(sorted((k, v) for k, v in parse_qsl(parts.query)
                                                           if k not in ('txSecret', 'txTime')))))


def event(source, ident, home, away, league, start, sport='', title=''):
    return dict(source=source, id=str(ident), home=str(home or ''), away=str(away or ''),
                league=str(league or ''), start=epoch(start), sport=str(sport), title=title, routes=[])


def eligible(row, now=None):
    now = now or time.time()
    return (bool(row['home'] and row['away']) and not BLOCK.search(row['title'] + row['league'])
            and row['start'] > 0 and -900 <= now - row['start'] <= 6 * 3600)


def route(row, line, url=''):
    return {key: row[key] for key in ('source', 'id', 'home', 'away', 'start')} | {'line': str(line), 'url': url}


def collect(source):
    result = []
    if source == '球吧':
        for page in range(1, 6):
            root = api(source, f'/api/matches?status=live&page_size=100&page={page}')
            items = root.get('items', [])
            for item in items:
                if item.get('status') != 'live' or not item.get('signal_count'):
                    continue
                row = event(source, item['id'], item['home_team']['name'], item['away_team']['name'],
                            item['competition']['name'], item.get('start_time') or item.get('match_time') or item.get('time'))
                # Some versions use kickoff_time; keep the original feed value, never invent "now".
                if not row['start']:
                    row['start'] = epoch(item.get('kickoff_time') or item.get('scheduled_at'))
                if eligible(row):
                    signals = api(source, f"/api/matches/{row['id']}/signals")
                    row['routes'] = [route(row, s['source_id']) for s in signals if s.get('enabled') and s.get('allow_embed') and s.get('type') == 'hls']
                    result.append(row)
            if len(items) < 100:
                break
    elif source == '大米':
        for item in api(source, '/list.json'):
            row = event(source, item.get('nami_id'), item.get('home_team'), item.get('away_team'), item.get('league_name'), item.get('match_time'))
            if eligible(row):
                row['needs_confirmation'] = True
                row['routes'] = [route(row, s['id'], s.get('url', '')) for s in item.get('signals', []) if not BLOCK.search(s.get('label', ''))]
                result.append(row)
    elif source == '咖啡':
        for page in range(1, 11):
            items = api(source, f'/api/v1/schedule?type=&page={page}&size=30&platform=pc').get('data', [])
            for item in items:
                # The room feed's numeric match_time is offset on this service; use its explicit schedule time.
                row = event(source, item.get('match_id') or item.get('id'), item.get('home_team'), item.get('away_team'),
                            item.get('league_name'), item.get('start_time'), item.get('type', ''))
                if item.get('status') != 'live' or not eligible(row):
                    continue
                row['routes'] = [route(row, s.get('room_id'), s.get('stream_url', '')) for s in item.get('archors', [])
                                 if s.get('room_id') and s.get('status') in ('online', 'live')]
                result.append(row)
            if len(items) < 30:
                break
    elif source == '豆包':
        schedules = api(source, '/api/v1/home/schedules?days=1&category=all&continuous=true&pageSize=30').get('data', {}).get('items', [])
        scheduled = {str((r.get('match') or r).get('matchId') or (r.get('match') or r).get('id')): r.get('match') or r for r in schedules}
        for page in range(1, 6):
            data = api(source, f'/api/v1/home/rooms?category=all&page={page}&pageSize=30&homeFallback=true').get('data', {})
            items = data.get('items', [])
            for item in items:
                info = item.get('match') or scheduled.get(str(item.get('matchId')), item)
                row = event(source, info.get('matchId') or info.get('id'), info.get('home') or info.get('teamA'),
                            info.get('away') or info.get('teamB'), info.get('league'), info.get('matchTime'),
                            info.get('sport', ''), item.get('title', ''))
                if info.get('status') != 1 or not eligible(row):
                    continue
                room = str(item.get('url') or info.get('playUrl') or '').removeprefix('/play/')
                if not room:
                    continue
                data_lines = api(source, '/api/v1/public/signals/' + room).get('data', {})
                lines = data_lines.get('signals', [])
                row['routes'] = [route(row, s.get('playId') or s.get('routeId') or str(s.get('url', '')).removeprefix('/play/')) for s in lines]
                if not row['routes']:
                    row['routes'] = [route(row, room)]
                result.append(row)
            if len(items) < 30:
                break
    else:
        today = dt.datetime.now(ZoneInfo('Asia/Shanghai')).date()
        matches = {}
        for day in (today, today - dt.timedelta(days=1)):
            for item in api(source, '/api/match/hot?date=' + day.isoformat()).get('data', {}).get('list', []):
                matches.setdefault(str(item.get('matchId')), item)
        rooms = api(source, '/api/room/hotAppRoom?size=100').get('data', {}).get('list', [])
        for item in matches.values():
            sport = str(item.get('matchType'))
            state = int(item.get('matchState', -1))
            # Football 2/3 = playing/half-time; basketball 2..7 = quarters/breaks/overtime.
            if not (sport == '1' and state in (2, 3) or sport == '2' and 2 <= state <= 7):
                continue
            row = event(source, item['matchId'], item.get('homeName'), item.get('awayName'), item.get('leagueName'), item.get('matchTime'), sport)
            if eligible(row):
                row['routes'] = [route(row, r['roomId']) for r in rooms if str(r.get('matchId')) == row['id'] and r.get('state') == 1
                                 and not r.get('isForceLogin') and not BLOCK.search(r.get('title', ''))]
                result.append(row)
    return [row for row in result if row['routes']]


def direct(url):
    return urlsplit(url).scheme in ('http', 'https') and urlsplit(url).path.lower().endswith(('.m3u8', '.flv', '.mp4'))


def route_key(spec):
    return hashlib.sha256('|'.join(str(spec[k]) for k in ('source', 'id', 'line', 'start')).encode()).hexdigest()[:24]


def rejection(spec):
    from .store import read
    from .review import blocked
    feedback = blocked('/sports/' + route_key(spec) + '.m3u8')
    if feedback:
        return feedback
    item = read('sports-rejections.json', {}).get(route_key(spec), {})
    return item.get('reason', '') if item.get('expires', 0) > time.time() else ''


def resolve(spec):
    source, ident, line = spec['source'], spec['id'], spec['line']
    if source == '球吧':
        current = api(source, '/api/matches/' + ident)
        current = current.get('data', current)
        if current.get('status') != 'live':
            raise ValueError('比赛已结束')
        url = ball_session(line)
    elif source == '大米':
        item = next((r for r in api(source, '/list.json') if str(r.get('nami_id')) == ident), None)
        if not item or canonical(item.get('home_team')) != canonical(spec['home']) or canonical(item.get('away_team')) != canonical(spec['away']):
            raise ValueError('比赛已移除或已切换')
        url = next((s.get('url') for s in item.get('signals', []) if str(s.get('id')) == line), '')
    elif source == '咖啡':
        item = api(source, '/api/v1/room/' + line).get('data', {})
        info = item.get('room_info') or {}
        if str(item.get('match_id') or info.get('match_id')) != ident or info.get('status') not in ('live', 'online'):
            raise ValueError('直播间已结束或已切换比赛')
        url = next((s.get('stream_url') for s in item.get('signals', []) if str(s.get('room_id')) == line and s.get('status') in ('online', 'live')), '')
    elif source == '豆包':
        item = api(source, '/api/v1/public/signals/' + line + '/play').get('data', {})
        if item.get('playable') is False:
            raise ValueError('比赛线路已关闭')
        url = urljoin(BASES[source], item.get('url', ''))
    else:
        item = api(source, '/api/room/detail?roomId=' + line).get('data', {})
        if item.get('state') != 1 or item.get('isForceLogin') or str(item.get('matchId')) != ident or BLOCK.search(item.get('title', '')):
            raise ValueError('直播间离线、需登录或已切换赛事')
        url = item.get('pullUrl', '')
    if not direct(url):
        raise ValueError('未返回可播放视频地址')
    return url


def speed_key(line):
    return quality_key(line, sports=True)


def quality_reason(spec, config):
    minimum = int(config.get('sports_min_height', 720))
    if int(spec.get('height', 0)) < minimum:
        return f'实测高度 {spec.get("height", 0)}p，低于体育最低 {minimum}p（未知分辨率也不发布）'
    if 0 < spec.get('fps', 0) < config.get('sports_min_fps', 20):
        return f'疑似低帧率预览：{spec["fps"]} fps'
    rate = max(spec.get('required_mbps', 0), spec.get('video_mbps', 0)) * 1000
    if 0 < rate < config.get('sports_min_kbps', 300):
        return f'疑似低码率预览：{rate:.0f} kbps'
    return ''


def finished_scoreboard(text):
    text = text.upper()
    return bool(re.search(r'\bFULL\s*TIME\b|\bFINISHED\b', text)
                or re.search(r'\bFT\b', text) and re.search(r'\b(?:90|120)\b|\d\s*[:\-]\s*\d', text))


def check_scoreboard(body):
    frame = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-filter_threads', '1',
                            '-protocol_whitelist', 'pipe', '-i', 'pipe:0', '-an', '-frames:v', '1',
                            '-vf', 'crop=iw:ih/4:0:0,scale=1920:-2', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
                           input=body, capture_output=True, timeout=8)
    if not frame.stdout.startswith(b'\x89PNG'):
        return  # The normal video decoder still has to pass below.
    ocr = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '11'],
                         input=frame.stdout, capture_output=True, timeout=5, env={**os.environ, 'OMP_THREAD_LIMIT': '1'})
    if ocr.returncode:
        raise ValueError('记分牌识别未能执行')
    if finished_scoreboard(ocr.stdout.decode('utf-8', 'replace')):
        raise ValueError('画面记分牌显示 FT/完场，已排除')


def build(previous=None, line_limit=8, event_limit=100):
    from .store import settings
    config = settings()
    minimum = int(config.get('sports_min_height', 720))
    started = time.monotonic()
    report, events = {}, []
    def load(source):
        try:
            found = collect(source)
            return source, found, {'目录': '成功', '有信号赛事': len(found)}
        except Exception as error:
            return source, [], {'目录': '失败', '原因': str(error)[:160]}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for source, found, status in pool.map(load, BASES):
            status['来源地址'] = BASES[source]
            report[source] = status
            events.extend(found)
    if all(value['目录'] == '失败' for value in report.values()):
        raise ValueError('所有赛事目录请求失败，保留上一版；' + json.dumps(report, ensure_ascii=False))
    trusted = [row for row in events if not row.get('needs_confirmation')]
    def corroborated(row):
        return any(same_fixture(row, other) for other in trusted)
    unconfirmed = sum(bool(row.get('needs_confirmation')) and not corroborated(row) for row in events)
    events = [row for row in events if not row.get('needs_confirmation') or corroborated(row)]
    # Merge strict ordered teams and near-identical kickoff, without swallowing youth/women qualifiers.
    grouped = []
    for row in events:
        same = next((g for g in grouped if same_fixture(g, row)), None)
        if same:
            same['routes'].extend(row['routes'])
        else:
            grouped.append(row.copy() | {'routes': list(row['routes'])})
    grouped.sort(key=lambda row: ('NBA' not in row['league'].upper(), row['start'], row['home']))
    candidates = [(row, spec) for row in grouped[:event_limit] for spec in row['routes']]
    # Test identical URLs once, even when referenced by several providers.
    seen_urls, measured, failed = {}, [], []
    import threading
    lock = threading.Lock()
    def check(pair):
        row, spec = pair
        try:
            if rejection(spec):
                raise ValueError(rejection(spec))
            url = spec.get('url') or resolve(spec)
            if not direct(url):
                raise ValueError('无直接视频地址')
            with lock:
                identity = stream_identity(url)
                future = seen_urls.get(identity)
                if future is None:
                    future = measurements.submit(measure, url, spec['source'])
                    seen_urls[identity] = future
            outcome = future.result()
            record = spec | outcome
            return row, record, None
        except Exception as error:
            return row, spec, str(error)[:160]
    def measure(url, source):
        metrics = {}
        proxied = False
        try:
            latency, _ = probe(url, fingerprint=False, decode=True, metrics=metrics, video_observer=check_scoreboard, sports=True, min_height=minimum)
        except Exception as error:
            if 'FT/完场' in str(error):
                raise
            if not urlsplit(url).path.lower().endswith('.m3u8'):
                raise
            metrics = {}
            latency, _ = probe(url, fingerprint=False, decode=True, headers={'Referer': BASES[source] + '/', 'Origin': BASES[source]},
                               metrics=metrics, video_observer=check_scoreboard, sports=True, min_height=minimum)
            proxied = True
        return dict(latency=latency, **{k: metrics[k] for k in ('mbps', 'required_mbps', 'width', 'height', 'fps', 'codec', 'video_mbps', 'variant_url', 'variant_checks', 'adaptive_note') if k in metrics}, proxy=proxied,
                    referer=BASES[source] + '/', checked=time.time(), resolved=url)
    with ThreadPoolExecutor(max_workers=4) as measurements, ThreadPoolExecutor(max_workers=8) as pool:
        for row, spec, error in pool.map(check, candidates):
            if not error:
                error = quality_reason(spec, config)
            if error:
                failed.append({'来源': spec['source'], '赛事': row['home'] + ' vs ' + row['away'], '线路': spec['line'], '原因': error})
            else:
                measured.append((row, spec))
    rows, registry, selected = [], {}, []
    for row in grouped[:event_limit]:
        good = sorted([s for r, s in measured if r is row], key=speed_key)
        unique, addresses = [], set()
        for spec in good:
            identity = stream_identity(spec['resolved'])
            if identity not in addresses:
                addresses.add(identity)
                unique.append(spec)
        links = []
        for spec in unique[:line_limit]:
            key = route_key(spec)
            registry[key] = spec
            links.append('/sports/' + key + '.m3u8')
            selected.append({'来源': spec['source'], '赛事': row['home'] + ' vs ' + row['away'], '线路': spec['line'],
                             '首帧秒': spec['latency'], '分片下载Mbps': spec['mbps'], '后端转发': spec['proxy']})
        if links:
            rows.append(['NBA' if 'NBA' in row['league'].upper() else '其他体育',
                         clean_title(row['league'] + ' ' + row['home'] + ' vs ' + row['away']), links])
    # Keep old TV playlist entries usable while the same fixture remains live.
    aliases = {}
    active = []
    for _, title, links in rows:
        first = registry[links[0].rsplit('/', 1)[-1].split('.')[0]]
        active.append(first | {'league': ''})
    def matching_live(old):
        return all(k in old for k in ('home', 'away', 'start')) and any(same_fixture(old | {'league': old.get('league', '')}, current) for current in active)
    for key, old in (previous or {}).get('routes', {}).items():
        expiry = old.get('checked', 0) + 3900
        if key not in registry and expiry > time.time() and matching_live(old):
            aliases[key] = {k: old[k] for k in ('home', 'away', 'start')} | {'expires': expiry}
    for key, old in (previous or {}).get('aliases', {}).items():
        if key not in registry and old.get('expires', 0) > time.time() and matching_live(old):
            aliases.setdefault(key, old)
    result = {'rows': rows, 'routes': registry, 'aliases': aliases, 'published': time.time()}
    summary = {'来源结果': report, '目录赛事': len(events), '合并后赛事': len(grouped), '检测线路': len(candidates),
               '无状态目录未确认进行中': unconfirmed,
               '体育最低分辨率': minimum,
               '实际测速视频地址': len(seen_urls), '解码通过线路': len(measured), '发布赛事': len(rows),
               '发布线路': len(registry), '每赛事线路上限': line_limit, '赛事上限': event_limit,
               '超出赛事上限': max(0, len(grouped) - event_limit), '线路测速': selected,
               '失效线路': failed, '耗时秒': round(time.monotonic() - started, 1)}
    return result, summary
