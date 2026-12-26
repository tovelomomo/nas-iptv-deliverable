"""Run the verified Android host sequentially after JS/Python checks."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from iptv.store import DATA, read

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / 'tools/android-probe'
STAGES = ('播放', '搜索', '分类')


def unavailable(entry, reason, status='unsupported'):
    return {'id': entry['id'], 'name': entry['name'], 'runtime': 'JAR',
            'checked': time.time(), 'passed': False, 'status': status,
            'source_ids': entry.get('source_ids', []),
            'aliases': entry.get('aliases', [entry['name']]),
            '_entry_ids': [entry['id']], '原因': reason,
            '阶段检查': {stage: '未执行 · ' + reason for stage in STAGES}}


def convert(report, entries):
    """Desktop and incomplete-stage results can never become published sites."""
    by_id = {entry['id']: entry for entry in entries}
    converted = []
    covered = set()
    if report.get('execution_host') != 'nas-android':
        return [unavailable(entry, '没有 NAS Android 执行记录', 'unverified') for entry in entries]
    for raw in report.get('records', []):
        ids = [key for key in raw.get('entry_ids', [raw['id']]) if key in by_id]
        if not ids:
            continue
        entry = by_id[ids[0]]
        error = raw.get('error') or raw.get('site_status', '检查未通过')
        stages = raw.get('stages', {})
        def stage_ok(stage):
            value = stages.get(stage) or (stages.get('播放解析') if stage == '播放' else '')
            return str(value).startswith(('通过', '替代通过'))
        passed = bool(raw.get('passed') and raw.get('site') and all(stage_ok(stage) for stage in STAGES))
        status = 'passed' if passed else 'failed'
        if not passed:
            if '运行环境无响应' in raw.get('site_status',''):
                status = 'unverified'
            elif 'Timeout' in error or '超时' in error:
                status = 'timeout'
            elif any(text in error for text in ('NoClassDef', 'ClassNotFound', 'NoSuchMethod',
                                                'UnsatisfiedLink', 'VerifyError', 'NotDexJarArchive')):
                status = 'incompatible'
        record = unavailable(entry, error, status)
        record.update(id=raw.get('content_id', raw['id']), passed=passed,
                      _entry_ids=ids, checked=raw.get('checked', time.time()),
                      elapsed=raw.get('elapsed', 0), stage_ms=raw.get('stage_ms', {}),executed=bool(stages),
                      诊断={key: raw[key] for key in ('search_sample', 'detail_sample', 'player_sample',
                                                  'player_errors', 'http_probe') if key in raw},
                      aliases=list(dict.fromkeys(name for key in ids
                                   for name in by_id[key].get('aliases', [by_id[key]['name']]))),
                      source_ids=list(dict.fromkeys(source for key in ids
                                      for source in by_id[key].get('source_ids', []))),
                      阶段检查={stage: (stages.get(stage) or (stages.get('播放解析') if stage == '播放' else '') or
                                    ('未通过 · ' + error if raw.get('failed_stage') in (stage, '播放解析') else '未执行'))
                                   for stage in STAGES})
        if passed:
            record['site'] = raw['site']
            record.pop('原因', None)
        converted.append(record)
        covered.update(ids)
    for entry in entries:
        if entry['id'] not in covered:
            converted.append(unavailable(entry, '本轮时间预算或运行环境中断，尚未检测', 'budget'))
    return converted


def run(entries, seconds, progress=None):
    if not read('android-jar-runtime.json', {}).get('enabled'):
        return [unavailable(entry, 'Android JAR 正式运行尚未启用') for entry in entries]
    deadline = time.monotonic() + max(0, seconds)
    started = False
    process = None
    try:
        if seconds < 30:
            return [unavailable(entry, '本轮剩余预算不足以启动 Android', 'budget') for entry in entries]
        started = True
        subprocess.run([sys.executable, str(ANDROID / 'environment.py'), 'start'],
                       check=True, capture_output=True, timeout=min(360, seconds))
        remaining = int(deadline - time.monotonic())
        if remaining < 1:
            return [unavailable(entry, '启动 Android 后本轮预算已用尽', 'budget') for entry in entries]
        with tempfile.TemporaryDirectory(prefix='nas-jar-batch-') as directory:
            manifest = Path(directory) / 'manifest.json'
            manifest.write_text(json.dumps({'entries': entries}, ensure_ascii=False))
            env = os.environ | {'IPTV_DATA': str(DATA.resolve()), 'IPTV_PROBE_INPUT': str(manifest),
                                'IPTV_PROBE_LIMIT': '0', 'IPTV_PROBE_SECONDS': str(remaining),
                                'IPTV_PROBE_EXPORT': '1'}
            with (Path(directory) / 'stderr.log').open('wb') as errors:
                launch_time = time.time()
                process = subprocess.Popen([sys.executable, str(ANDROID / 'pilot.py')],
                                           env=env, stdout=subprocess.DEVNULL, stderr=errors)
                last_update = 0
                while process.poll() is None:
                    if time.monotonic() > deadline:
                        process.terminate()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                        break
                    report = read('jar-pilot.json', {})
                    if report.get('updated', 0) > last_update and report.get('started', 0) >= launch_time - 1:
                        last_update = report['updated']
                        if progress:
                            progress(report)
                    time.sleep(2)
                report = read('jar-pilot.json', {})
                if report.get('started', 0) < launch_time - 1:
                    raise RuntimeError('Android runner did not create a current report')
                return convert(report, entries)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        detail = getattr(error, 'stderr', b'') or str(error)
        if isinstance(detail, bytes):detail = detail.decode(errors='replace')
        reason = 'Android 运行环境未完成：' + detail.strip().splitlines()[-1][:240]
        return [unavailable(entry, reason, 'unverified') for entry in entries]
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if started:
            # Release the Android sandbox container after each batch; the next batch recreates it on demand.
            try:
                subprocess.run([sys.executable, str(ANDROID / 'environment.py'), 'stop'],
                               check=False, capture_output=True, timeout=60)
                subprocess.run(['docker', 'rm', '-f', 'iptv-android-probe'],
                               check=False, capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
        if started:
            subprocess.run([sys.executable, str(ANDROID / 'environment.py'), 'stop'],
                           capture_output=True, timeout=60)
