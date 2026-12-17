"""Fetch the common host libraries from their primary Maven repository."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from iptv.core import fetch
root = Path(__file__).parent / 'libs'
root.mkdir(exist_ok=True)
for coordinate in ['com/squareup/okhttp3/okhttp/3.12.13/okhttp-3.12.13',
                   'com/squareup/okio/okio/1.17.5/okio-1.17.5',
                   'org/jsoup/jsoup/1.15.4/jsoup-1.15.4',
                   'com/google/code/gson/gson/2.10.1/gson-2.10.1']:
    for suffix in ('.jar', '.pom'):
        target = root / (coordinate.rsplit('/', 1)[-1] + suffix)
        if not target.exists():
            target.write_bytes(fetch('https://repo.maven.apache.org/maven2/' + coordinate + suffix,
                                     limit=4_000_000, timeout=12)[1])
    print(coordinate, flush=True)
