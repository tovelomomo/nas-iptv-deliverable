from collections import Counter


def diagnostics(entries):
    groups = Counter()
    for row in entries:
        text = str(row.get('原因') or row.get('加载错误') or '')
        stages = row.get('阶段检查', {})
        if row.get('passed'):
            label = '三项通过'
        elif row.get('status') == 'incompatible':
            label = '宿主接口、依赖或包装不兼容'
        elif row.get('status') == 'unverified':
            label = '运行环境异常，源未判定'
        elif row.get('status') == 'unsupported':
            label = '缺运行环境，未执行'
        elif any(code in text for code in ('HTTP 401', 'HTTP 403')):
            label = '插件下载受限（401/403）'
        elif 'HTTP 404' in text:
            label = '插件下载地址失效（404）'
        elif 'HTMLInsteadOfPlugin' in text:
            label = '下载到网页，非插件'
        elif '网络请求失败' in text or row.get('status') == 'timeout':
            label = '网络或检测超时'
        elif '失败' in str(stages.get('播放', '')):
            label = '播放链路未通过'
        else:
            label = '规则、依赖或其他执行错误'
        groups[label] += 1
    return dict(groups)
