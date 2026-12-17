import argparse
import json
import os
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "seed"
DATA = Path(os.getenv("IPTV_DATA", ROOT / "data"))
PUBLISHED = DATA / "published"


def copy_published():
    PUBLISHED.mkdir(parents=True, exist_ok=True)
    copied = 0
    for src in sorted(SEED.glob("*.json")):
        dst = PUBLISHED / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
            copied += 1
    source = SEED / "plugin-assets"
    if source.exists():
        target = PUBLISHED / "plugin-assets"
        target.mkdir(parents=True, exist_ok=True)
        for jar in source.glob("*.jar"):
            if not (target / jar.name).exists():
                shutil.copy2(jar, target / jar.name)
                copied += 1
    return copied


def import_sources():
    path = SEED / "sources.json"
    if not path.exists():
        return 0
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA / "iptv.db", timeout=60)
    conn.execute("""CREATE TABLE IF NOT EXISTS sources (
        id INTEGER PRIMARY KEY, kind TEXT, value TEXT, origin TEXT,
        enabled INTEGER DEFAULT 1, UNIQUE(kind,value))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS verified_sources (
        source_id INTEGER PRIMARY KEY, last_pass REAL NOT NULL)""")
    count = 0
    for row in json.load(open(path, encoding="utf-8")):
        cur = conn.execute("INSERT OR IGNORE INTO sources(id,kind,value,origin,enabled) VALUES (?,?,?,?,?)",
                           (row["id"], row["kind"], row["url"], row["origin"], 1 if row.get("enabled", True) else 0))
        count += cur.rowcount
        if row.get("verified"):
            conn.execute("INSERT OR IGNORE INTO verified_sources(source_id,last_pass) VALUES (?,?)",
                         (row["id"], row["verified"]))
    conn.commit()
    conn.close()
    return count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    PUBLISHED.mkdir(parents=True, exist_ok=True)
    if args.force:
        for src in SEED.glob("*.json"):
            shutil.copy2(src, PUBLISHED / src.name)
    files = copy_published()
    sources = import_sources()
    print(json.dumps({"seed_files": files, "seeded_sources": sources}, ensure_ascii=False))


if __name__ == "__main__":
    main()
