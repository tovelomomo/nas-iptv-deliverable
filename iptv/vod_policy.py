"""VOD station admission rules, separate from IPTV keyword rules."""
import re
import unicodedata

KEEP = ['短剧', '短劇', '红果', '热播', '熱播', '4K', '弹幕', '秒播', '不卡',
        '影视', '影視', '电影', '電影', '剧', '劇', '综艺', '綜藝', '纪录', '紀錄',
        '动漫', '動畫', '爱奇艺', '爱奇异', '愛奇藝', '优酷', '優酷', '芒果', '腾讯',
        '騰訊', '蓝光', '高清', '点播', '點播', '多线', '多線', '新片', '影院', '荐片', '资源']
BLOCK = [
    # 直播与电视台
    '直播', 'LIVE', '电视', '卫视', '央视', 'CCTV', 'CGTN', '虎牙', '斗鱼', '电台', '广播',
    '体育', '球赛', '赛事', '足球', '篮球',
    # 非影视音视频
    '音乐', '歌曲', '演唱', '歌手', '热舞', '舞蹈', '广场舞', '相声', '小品', '评书',
    '戏曲', '听书', '有声', '播客', 'MTV', 'MV', '演唱会',
    # 教育少儿
    '课堂', '教学', '教程', '教育', '儿童', '少儿', '启蒙', '小学', '初中', '高中',
    '幼儿', '考试', '考研', '网课', '培训',
    # 网盘存储与工具
    '网盘', '云盘', '阿里', '夸克', '磁力', 'P2P', 'Alist', 'WebDAV', '存储', '推送',
    'Token', '设置', '商店', '二维码', '扫码', '验证码', '配置', '说明', '公告',
    '下载', '测速', '工具', '订阅', '解锁', '授权', '会员', '充值', '客服', '公众号',
    '微信', '电报', 'Telegram',
    # 搜索导流与其他内容
    '搜搜', '盘搜', '米搜', '夸搜', '易搜', '导航', '小说', '漫画', '美食', '中医',
    '药区', '健身', '购物', '商品', '电商', '外卖', '地图', '天气', '新闻', '财经',
    '股票', '彩票', '游戏', '棋牌', '麻将', '斗地主',
    # 低俗与成人
    '美女', '女团', '搭讪', '伦理', '倫理', '福利', '成人', '色情', '情色', '18禁',
    '十八禁', '里番', '肉番', '无码', '有码', '女优', '三级', '限制级', 'AV', 'FC2',
    'JAV', 'hentai', 'porn', 'xxx',
]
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
    # 站点名称多为随意命名，不强制命中保留词；由黑名单与后续实测、内容审核把关。
    return True, '按黑名单准入 · 待实测'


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
