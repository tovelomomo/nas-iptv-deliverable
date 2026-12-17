import hashlib
import time
from .store import read, publish


def feedback_key(url):
    return hashlib.sha256(url.encode()).hexdigest()


def blocked(url):
    row = read('line-feedback.json', {}).get(feedback_key(url), {})
    return row.get('reason', '') if row.get('expires', 0) > time.time() else ''


def record(url, reason):
    entries = {k: v for k, v in read('line-feedback.json', {}).items() if v.get('expires', 0) > time.time()}
    entries[feedback_key(url)] = {'url': url, 'reason': reason, 'created': time.time(), 'expires': time.time() + 86400}
    publish('line-feedback.json', entries)


def guarded_publish(old, proposed, report):
    from .store import settings
    held = []
    for name in ('live', 'vod'):
        baseline = len(old.get(name, []))
        if name == 'live':
            baseline = min(baseline, settings()['channel_limit'])
        size = len(proposed.get(name, []))
        if (baseline >= 5 and size < baseline * .4) or (baseline > 0 and size == 0):
            held.append(name)
    if held:
        publish('catalog-review.json', {'candidate': proposed, 'held': held, 'created': time.time(),
                                       'summary': {k: [len(old.get(k, [])), len(proposed.get(k, []))] for k in held}})
        report['发布保护'] = '数量骤降，保留当前 ' + ','.join(held) + '；请在后台复核待发布版本'
        proposed = proposed.copy()
        for name in held:
            for key in old:
                if key == name or key.startswith(name + '_'):
                    proposed[key] = old[key]
    publish('catalog.json', proposed)
