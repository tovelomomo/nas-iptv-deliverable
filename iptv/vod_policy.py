"""VOD station admission rules, separate from IPTV keyword rules."""
import re
import unicodedata

KEEP = ['短剧', '短劇', '红果', '热播', '熱播', '4K', '弹幕', '秒播', '不卡',
        '影视', '影視', '电影', '電影', '剧', '劇', '综艺', '綜藝', '纪录', '紀錄',
        '动漫', '動畫', '爱奇艺', '爱奇异', '愛奇藝', '优酷', '優酷', '芒果', '腾讯',
        '騰訊', '蓝光', '高清', '点播', '點播', '多线', '多線', '新片', '影院', '荐片', '资源']
BLOCK = ['直播', 'LIVE', '虎牙', '斗鱼', '央视', 'CCTV', 'CGTN', '音乐', '歌曲', '演唱',
         '歌手', '热舞', '舞蹈', '相声', '小品', '评书', '课堂', '教学', '教程', '教育',
         '儿童', '少儿', '启蒙', '小学', '初中', '高中', '幼儿', '网盘', '云盘', '阿里',
         '夸克', '磁力', 'P2P', 'Alist', 'WebDAV', '存储', '推送', 'Token', '设置', '商店',
         '小说', '听书', '有声', '美食', '中医', '药区', '健身', '戏曲', '搜搜', '盘搜',
         '米搜', '夸搜', '易搜', '美女', '女团', '搭讪', '伦理', '倫理',
         '成人', '色情', '情色', '18禁', '十八禁', '里番', '肉番', '女优', 'AV']
ADULT_TERMS = ('成人', '色情', '情色', '18禁', '十八禁', '里番', '肉番', '无码', '有码',
               '女优', '三级片', '限制级', '性爱', '性交', '做爱', '淫', '姦', '巨乳',
               '痴女', '人妻', '熟女', '丝袜诱惑', '制服诱惑', 'fc2', 'jav', 'hentai', 'porn')


def normalized(value):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', str(value)).casefold())


def station_decision(site, keep=KEEP, block=BLOCK):
    label = normalized(str(site.get('name') or '') + ' ' + str(site.get('key') or ''))
    for word in block:
        if normalized(word) and normalized(word) in label:
            return False, '排除词：' + word
    # Standard APIs with generic names are checked using their actual categories.
    if str(site.get('type')) in ('0', '1'):
        return True, '检查实际影视分类'
    if any(normalized(word) and normalized(word) in label for word in keep):
        return True, '命中影视保留词'
    return False, '未命中影视保留词'


def content_allowed(item):
    label = normalized(item.get('type_name') or '')
    if any(normalized(word) in label for word in BLOCK):
        return False
    raw = ' '.join(str(item.get(key) or '') for key in
                   ('vod_name', 'type_name', 'vod_class', 'vod_remarks'))
    text = normalized(raw)
    if any(normalized(word) in text for word in ADULT_TERMS):
        return False
    return not re.search(r'(?<![a-z0-9])av(?![a-z0-9])', unicodedata.normalize('NFKC', raw).casefold())
