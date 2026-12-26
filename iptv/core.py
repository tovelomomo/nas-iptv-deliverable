import base64
import concurrent.futures
import ipaddress
import json
import re
import socket
import subprocess
import time
import unicodedata
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

BALL = "https://www.qiuba008.vip"
BLOCK_GROUP = re.compile(r"虎牙|斗鱼|抖音|快手|来疯|酷狗|Twitch|歌曲|歌手|模特|热曲|点播|主播|直播间", re.I)
TV_GROUP = re.compile(r"央卫|央视|央視|卫视|衛視|地方台|省台|港澳台|电视台")
TV_NAME = re.compile(r"^CCTV|卫视|衛視|电视台|電視台|^CGTN|^凤凰|^鳳凰|^TVB", re.I)
URL_PATTERN = re.compile(r'https?://[^\s"\'<>，。]+', re.I)


def fetch(url, limit=2_000_000, payload=None, headers=None, timeout=7, allow_private=False):
    for _ in range(4):
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username:
            raise ValueError('不支持的地址')
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        addresses = {item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        if not allow_private and (not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses)):
            raise ValueError('禁止访问内网地址')
        addr = ','.join(f'[{ip}]' if ':' in ip else ip
                        for ip in sorted(addresses, key=lambda value: (':' in value, value)))
        command = ['curl', '-q', '-sS', '--noproxy', '*', '--proto', '=http,https',
                   '--connect-timeout', '3', '--max-time', str(timeout), '--max-filesize', str(limit),
                   '--resolve', f'{host}:{port}:{addr}', '-D', '-', '-A', 'Mozilla/5.0']
        for key, value in (headers or {}).items():
            command.extend(['-H', f'{key}: {value}'])
        if payload is not None:
            command.extend(['-H', 'Content-Type: application/json', '--data-binary', json.dumps(payload)])
        command.extend(['--', url])
        result = subprocess.run(command, capture_output=True, timeout=timeout + 2)
        response = result.stdout
        partial_media = headers and 'Range' in headers and result.returncode in (28, 63) and len(response) > 4096
        if result.returncode and not partial_media:
            raise ValueError(f'网络请求失败 ({result.returncode})')
        while True:
            head, body = response.split(b'\r\n\r\n', 1)
            status = int(head.splitlines()[0].split()[1])
            if status >= 200:
                break
            response = body
        if 200 <= status < 300:
            return url, body
        location = re.search(rb'^location:\s*([^\r\n]+)', head, re.I | re.M)
        if status not in (301, 302, 303, 307, 308) or not location or (headers and 'Authorization' in headers) or payload is not None:
            raise ValueError(f'HTTP {status}')
        url = urljoin(url, location[1].decode().strip())
    raise ValueError('重定向过多')


def json_fetch(url, **kwargs):
    return json.loads(fetch(url, **kwargs)[1])


def clean_title(value):
    return ' '.join(str(value).replace(',', '，').replace('#', '＃').replace('$', '＄').split())[:120]


def key_name(name):
    name = unicodedata.normalize('NFKC', name).upper()
    name = re.sub(r'(超高清|高清|标清|HD|SD|4K|8K|HEVC|H265|\[.*?\]|\(.*?\))', '', name)
    name = re.sub(r'[\s_-]+', '', name)
    match = re.match(r'^CCTV(\d{1,2})(\+)?', name)
    if match:
        return 'CCTV-' + match[1] + (match[2] or '')
    match = re.fullmatch(r'央视([一二三四五六七八九十]+)套.*', name)
    if match:
        names = '一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六 十七'.split()
        if match[1] in names:
            return f'CCTV-{names.index(match[1]) + 1}'
    return name


def parse_live(data, base='', keywords=(), stats=None):
    rows = []
    group, title, channel_id = '', '', ''
    for line in data.splitlines():
        line = line.strip()
        if line.startswith('#EXTINF:'):
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', line))
            title = re.sub(r'"[^"]*"', '""', line).partition(',')[2].strip()
            group, channel_id = attrs.get('group-title', ''), attrs.get('tvg-id', '')
            continue
        if ',#genre#' in line.lower():
            group, title = line.split(',', 1)[0], ''
            continue
        if not line or line.startswith('#'):
            continue
        if ',' in line and not line.startswith(('https://', 'http://')):
            title, line = line.split(',', 1)
        is_tv = title and (TV_GROUP.search(group) or TV_NAME.search(title))
        blocked = BLOCK_GROUP.search(group) or BLOCK_GROUP.search(title)
        keyword_blocked = any(word.casefold() in (title + ' ' + group).casefold() for word in keywords)
        if is_tv and not blocked and not keyword_blocked:
            for url in line.split('#'):
                absolute = urljoin(base, url.strip())
                if urlsplit(absolute).scheme in ('http', 'https') and '$' not in absolute:
                    rows.append((clean_title(title), clean_title(group), clean_title(channel_id), absolute))
        elif title and stats is not None:
            stats['配置关键词过滤条目' if keyword_blocked else '电视台规则过滤条目'] += 1
        title = ''


    return rows


def hls_variants(url, body):
    lines = body.decode('utf-8-sig', 'replace').splitlines()
    variants = []
    for i, line in enumerate(lines):
        if not line.startswith('#EXT-X-STREAM-INF:'):
            continue
        attrs = dict(re.findall(r'([A-Z-]+)=([^,]+)', line))
        dimensions = re.search(r'(\d+)x(\d+)', attrs.get('RESOLUTION', ''))
        target = next((v.strip() for v in lines[i + 1:] if v.strip() and not v.startswith('#')), '')
        if target:
            variants.append({'url': urljoin(url, target), 'height': int(dimensions[2]) if dimensions else 0,
                             'fps': float(attrs.get('FRAME-RATE', '0')), 'bandwidth': int(attrs.get('BANDWIDTH', '0'))})
    return variants


def filter_hls_quality(body, min_height, min_fps=0, min_kbps=0):
    """Keep audio declarations but remove video variants below the chosen floor."""
    lines = body.decode('utf-8-sig').splitlines()
    if not any(line.startswith('#EXT-X-STREAM-INF:') for line in lines):
        return body
    output = []; skip = False; kept = 0
    for line in lines:
        if line.startswith('#EXT-X-I-FRAME-STREAM-INF:'):
            continue
        if line.startswith('#EXT-X-STREAM-INF:'):
            size = re.search(r'RESOLUTION=(\d+)x(\d+)', line)
            frame = re.search(r'FRAME-RATE=([0-9.]+)', line)
            bandwidth = re.search(r'(?:^|[:,])BANDWIDTH=(\d+)', line)
            skip = (not size or int(size[2]) < min_height
                    or (frame is not None and 0 < float(frame[1]) < min_fps)
                    or (bandwidth is not None and 0 < int(bandwidth[1]) < min_kbps * 1000))
            if not skip:
                output.append(line); kept += 1
        elif line.strip() and not line.startswith('#'):
            if not skip: output.append(line)
            skip = False
        elif not skip:
            output.append(line)
    if not kept:
        raise ValueError('主播放列表没有满足最低清晰度的档位')
    return ('\n'.join(output) + '\n').encode()


def select_play_variant(url, height, fps=0, headers=None, min_height=0):
    current, body = fetch(url, headers=headers)
    variants = hls_variants(current, body)
    if not variants:
        return current
    variants = [v for v in variants if v['height'] >= min_height]
    if not variants:
        # Some refreshed playlists drop RESOLUTION entirely; build-time probing already
        # measured the real level, so keep unknown-resolution variants instead of rejecting.
        unknown = [v for v in hls_variants(current, body) if not v['height']]
        if not unknown:
            raise ValueError('刷新后的线路没有符合最低清晰度的档位')
        variants = unknown
    return min(variants, key=lambda v: (abs(v['height'] - height), abs(v['fps'] - fps), -v['bandwidth']))['url']


def probe(url, fingerprint=True, decode=False, headers=None, metrics=None, video_observer=None, sports=False, min_height=0, allow_private=False):
    started = time.monotonic()
    initial = fetch(url, limit=4_000_000, headers={**(headers or {}), 'Range': 'bytes=0-3999999'}, allow_private=allow_private)
    variants = hls_variants(*initial) if initial[1].lstrip(b'\xef\xbb\xbf\r\n ').startswith(b'#EXTM3U') else []
    if not variants:
        return _probe_single(url, fingerprint, decode, headers, metrics, video_observer, initial, started, allow_private)
    from .quality import quality_key
    levels = {}
    for row in sorted(variants, key=lambda v: (-v['height'], -v['fps'], -v['bandwidth'])):
        levels.setdefault((row['height'], row['fps']) if row['height'] else row['bandwidth'], row)
    choices = list(levels.values())
    # Bound network work; include a lower rung as a fallback even with many variants.
    choices = choices[:3] + choices[-1:] if len(choices) > 4 else choices
    passed, checks = [], []
    for row in choices:
        measured = {}
        try:
            elapsed, signature = _probe_single(row['url'], fingerprint, decode, headers, measured, video_observer, allow_private=allow_private)
            if measured.get('height', 0) < min_height:
                raise ValueError('低于最低清晰度')
            passed.append((measured | {'latency': elapsed, 'variant_url': row['url']}, signature))
            checks.append({'高度': measured.get('height'), '结果': '通过'})
        except Exception as error:
            checks.append({'声明高度': row['height'], '结果': str(error)[:120]})
    if not passed:
        raise ValueError('所有码率档位未通过检测：' + json.dumps(checks, ensure_ascii=False))
    selected, signature = min(passed, key=lambda pair: quality_key(pair[0], sports=sports))
    if re.search(rb'#EXT-X-MEDIA:[^\r\n]*TYPE=AUDIO', initial[1]):
        # Keep the master when audio is separate, so a bare video variant cannot mute playback.
        selected['variant_url'] = ''
        selected['adaptive_note'] = '外置音轨保留主播放入口'
    if metrics is not None:
        metrics.update(selected | {'variant_checks': checks})
    return selected['latency'], signature


def _probe_single(url, fingerprint=True, decode=False, headers=None, metrics=None, video_observer=None, initial=None, started=None, allow_private=False):
    started = started or time.monotonic()
    current, body = initial or fetch(url, limit=4_000_000, headers={**(headers or {}), 'Range': 'bytes=0-3999999'}, allow_private=allow_private)
    transfer_started = started
    is_hls = body.lstrip(b'\xef\xbb\xbf\r\n ').startswith(b'#EXTM3U')
    if is_hls:
        for _ in range(3):
            lines = body.decode('utf-8-sig', 'replace').splitlines()
            refs = [line.strip() for line in lines if line.strip() and not line.startswith('#')]
            if not refs:
                raise ValueError('HLS 无分片')
            variant = any(line.startswith('#EXT-X-STREAM-INF:') for line in lines)
            parent = current
            transfer_started = time.monotonic()
            current, body = fetch(urljoin(current, refs[0] if variant else refs[-1]), limit=16_000_000, headers=headers, allow_private=allow_private)
            if not variant and metrics is not None:
                metrics.update(bytes=len(body), transfer_seconds=round(time.monotonic() - transfer_started, 4))
                durations = re.findall(r'#EXTINF:([0-9.]+)', '\n'.join(lines))
                if durations:
                    metrics['required_mbps'] = round(len(body) * 8 / max(float(durations[-1]), .001) / 1_000_000, 3)
            if not variant:
                key_tag = map_tag = ''
                for line in lines:
                    if line.startswith('#EXT-X-KEY:'):
                        key_tag = line
                    if line.startswith('#EXT-X-MAP:'):
                        map_tag = line
                    if line.strip() == refs[-1]:
                        break
                if 'METHOD=AES-128' in key_tag:
                    uri = re.search(r'URI="([^"]+)"', key_tag)
                    if not uri:
                        raise ValueError('HLS 缺少密钥地址')
                    _, key = fetch(urljoin(parent, uri[1]), limit=1024, headers=headers, allow_private=allow_private)
                    iv_tag = re.search(r'IV=0x([0-9a-fA-F]+)', key_tag)
                    sequence = re.search(r'#EXT-X-MEDIA-SEQUENCE:(\d+)', '\n'.join(lines))
                    iv = bytes.fromhex(iv_tag[1].zfill(32)) if iv_tag else (int(sequence[1]) + len(refs) - 1 if sequence else len(refs) - 1).to_bytes(16, 'big')
                    if len(key) != 16 or len(iv) != 16:
                        raise ValueError('HLS 密钥或 IV 无效')
                    decrypted = subprocess.run(['openssl', 'enc', '-d', '-aes-128-cbc', '-K', key.hex(), '-iv', iv.hex()],
                                               input=body, capture_output=True, timeout=5)
                    if decrypted.returncode:
                        raise ValueError('HLS 分片解密失败')
                    body = decrypted.stdout
                initialization = re.search(r'URI="([^"]+)"', map_tag)
                if initialization:
                    _, initial = fetch(urljoin(parent, initialization[1]), limit=2_000_000, headers=headers, allow_private=allow_private)
                    body = initial + body
                break
        if body.startswith(b'#EXTM3U') or len(body) < 512 or body.lstrip().startswith((b'<', b'{')):
            raise ValueError('媒体分片无效')
    elif not (body.startswith(b'FLV') or body[:1] == b'G' or body[4:8] in (b'ftyp', b'styp')):
        raise ValueError('无法识别媒体')
    if not is_hls and metrics is not None:
        metrics.update(bytes=len(body), transfer_seconds=round(time.monotonic() - transfer_started, 4))
    if metrics is not None:
        metrics['mbps'] = round(metrics.get('bytes', 0) * 8 / max(metrics.get('transfer_seconds', 0), .001) / 1_000_000, 3)
    signature = frame_signature(body) if fingerprint else []
    if decode and not signature:
        frame = subprocess.run(['ffmpeg', '-v', 'error', '-threads', '1', '-filter_threads', '1',
                                '-protocol_whitelist', 'pipe', '-i', 'pipe:0', '-an',
                                '-frames:v', '1', '-vf', 'scale=16:16', '-pix_fmt', 'gray',
                                '-f', 'rawvideo', 'pipe:1'], input=body, capture_output=True, timeout=8)
        if len(frame.stdout) < 256:
            raise ValueError('媒体已获取，视频帧解码失败')
    latency = round(time.monotonic() - started, 3)
    if video_observer is not None:
        video_observer(body)
    if metrics is not None:
        from .quality import media_quality
        metrics.update(media_quality(body))
    return latency, signature


def frame_signature(body):
    try:
        result = subprocess.run(
            ['ffmpeg', '-v', 'error', '-threads', '1', '-filter_threads', '1', '-protocol_whitelist', 'pipe', '-i', 'pipe:0',
             '-an', '-vf', 'fps=1,scale=9:8,format=gray', '-frames:v', '6',
             '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1'],
            input=body, capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return []
    frames = []
    for offset in range(0, len(result.stdout) - 71, 72):
        frame = result.stdout[offset:offset + 72]
        if max(frame) - min(frame) < 40:
            continue
        bits = ''.join('1' if frame[i] > frame[i + 1] else '0' for i in range(72) if i % 9 != 8)
        frames.append(int(bits, 2))
    return frames


def similar(first, second):
    if len(first) < 3 or len(second) < 3 or len(set(first)) < 3 or len(set(second)) < 3:
        return False
    return any(sum((a ^ b).bit_count() <= 5 for a, b in zip(first[max(shift, 0):], second[max(-shift, 0):])) >= 3
               for shift in range(-3, 4))


def ball_session(source_id):
    data = json_fetch(BALL + '/api/play/session', payload={'source_id': int(source_id)},
                      headers={'Origin': BALL, 'Referer': BALL + '/'})
    if data.get('type') != 'hls':
        raise ValueError('球吧非 HLS 线路')
    encoded = re.sub(r'^[\w-]+_b64:', '', data.get('real_url_encrypted', ''))
    url = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode() if encoded else data.get('play_url', '')
    if url.startswith('//'):
        url = 'https:' + url
    if urlsplit(url).scheme not in ('http', 'https'):
        raise ValueError('球吧没有可直连地址')
    return url


def ball_events():
    data = json_fetch(BALL + '/api/matches?status=live&page_size=100')
    matches = [row for row in data['items'] if row.get('status') == 'live' and row.get('signal_count')]
    def resolve(match):
        group = 'NBA' if 'NBA' in match['competition']['name'].upper() else '其他体育'
        name = clean_title(f"{match['competition']['name']} {match['home_team']['name']} vs {match['away_team']['name']}")
        signals = json_fetch(f"{BALL}/api/matches/{int(match['id'])}/signals")
        links = []
        for signal in signals:
            if signal.get('type') != 'hls' or not signal.get('enabled') or not signal.get('allow_embed'):
                continue
            try:
                source_id = int(signal['source_id'])
                probe(ball_session(source_id), fingerprint=False)
                links.append(f'/sport/{source_id}.m3u8')
            except Exception:
                continue
            if len(links) >= 3:
                break
        return [group, name, links]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(resolve, matches[:30]))
    return [row for row in rows if row[2]], len(matches)


def parse_vod_links(data):
    for line in data.splitlines():
        title, separator, url = line.strip().partition(',')
        if not separator:
            url = title
            title = urlsplit(url).path.rsplit('/', 1)[-1]
        if url.startswith(('http://', 'https://')) and title:
            yield clean_title(title), url.strip()


def cms_url(base, **params):
    parts = urlsplit(base)
    query = dict(parse_qsl(parts.query))
    query.update(params)
    return urlunsplit(parts._replace(query=urlencode(query)))
