import contextlib
import json
import os
import sqlite3
import time
from pathlib import Path
from .vod_policy import KEEP, BLOCK

DATA = Path(os.getenv('IPTV_DATA', 'data'))
PUBLIC = DATA / 'published'
PUBLIC.mkdir(parents=True, exist_ok=True)
DEFAULT_CHANNEL_BLOCK_KEYWORDS = ['广播', '购', '电台']
DEFAULTS = {'keywords': [], 'channel_block_keywords': list(DEFAULT_CHANNEL_BLOCK_KEYWORDS),
            'line_limit': 3, 'channel_limit': 250, 'byte_limit': 180000,
            'live_max_height': 1080,
            'sports_line_limit': 8, 'sports_event_limit': 100,
            'sports_min_height': 720,
            'sports_min_fps': 20, 'sports_min_kbps': 300,
            'health_once_daily': True, 'health_schedule_fixed': True,
            'vod_plugin_limit': 60, 'vod_search_seconds': 3, 'vod_hls_proxy': False,
            'vod_keep_keywords': KEEP, 'vod_block_keywords': BLOCK,
            'search_minutes': 15, 'search_queries': 12, 'search_pages': 40,
            'tokens_run': 20000, 'tokens_day': 40000, 'log_days': 14}


@contextlib.contextmanager
def db():
    with contextlib.closing(sqlite3.connect(DATA / 'iptv.db', timeout=60)) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        with conn:
            yield conn


def init():
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY, kind TEXT, value TEXT, origin TEXT,
                enabled INTEGER DEFAULT 1, UNIQUE(kind,value)
            );
            CREATE TABLE IF NOT EXISTS source_health (
                source_id INTEGER PRIMARY KEY, checked REAL NOT NULL, report TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS verified_sources (
                source_id INTEGER PRIMARY KEY, last_pass REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY, kind TEXT, query TEXT, status TEXT,
                created REAL, started REAL, finished REAL, report TEXT
            );
            CREATE TABLE IF NOT EXISTS summaries (
                day TEXT PRIMARY KEY, value TEXT
            );
            CREATE TABLE IF NOT EXISTS vod_route_health (
                host TEXT PRIMARY KEY, checked REAL NOT NULL, latency REAL NOT NULL, failures INTEGER NOT NULL
            );
        """)
        conn.execute("""
            INSERT OR IGNORE INTO verified_sources(source_id,last_pass)
            SELECT source_id,checked FROM source_health
            WHERE coalesce(json_extract(report,'$.媒体通过'),0)>0
               OR coalesce(json_extract(report,'$.媒体抽测通过接口'),0)>0
               OR json_extract(report,'$.结果')='片单可读，媒体抽测通过'
        """)
        conn.execute("INSERT OR IGNORE INTO sources(kind,value,origin) SELECT ?,?,? "
                     "WHERE NOT EXISTS (SELECT 1 FROM sources WHERE kind='live' AND origin='参考源')",
                     ('live', 'https://iptv.445569.xyz/live.m3u', '参考源'))


def settings():
    with db() as conn:
        return DEFAULTS | {key: json.loads(value) for key, value in conn.execute('SELECT key,value FROM settings')}


def live_keywords(config=None):
    config = config or settings()
    return list(dict.fromkeys([str(word).strip() for word in
                               list(config.get('channel_block_keywords', [])) + list(config.get('keywords', []))
                               if str(word).strip()]))


def channel_filters():
    value = read('channel-filters.json', {})
    entries = value.get('channels', []) if isinstance(value, dict) else []
    return {'channels': [entry for entry in entries if isinstance(entry, dict) and entry.get('key')]}


def save_channel_filters(filters):
    publish('channel-filters.json', {'channels': filters.get('channels', [])})


def enqueue(kind, query=''):
    with db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute("SELECT 1 FROM jobs WHERE kind=? AND status IN ('queued','running') AND query=?",
                        (kind, query)).fetchone():
            return
        conn.execute("INSERT INTO jobs(kind,query,status,created) VALUES (?,?,'queued',?)",
                     (kind, query, time.time()))


def read(name, default):
    path = PUBLIC / name
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def publish(name, value):
    path = PUBLIC / name
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
    temporary.replace(path)


def save_source_health(source_id, kind, value, report):
    with db() as conn:
        checked = time.time()
        saved = conn.execute(
            "INSERT OR REPLACE INTO source_health(source_id,checked,report) "
            "SELECT id,?,? FROM sources WHERE id=? AND kind=? AND value=?",
            (checked, json.dumps(report, ensure_ascii=False), source_id, kind, value),
        )
        if saved.rowcount and (report.get('媒体通过', 0) or report.get('媒体抽测通过接口', 0)
                               or report.get('结果') == '片单可读，媒体抽测通过'):
            conn.execute('INSERT OR REPLACE INTO verified_sources VALUES (?,?)', (source_id, checked))
