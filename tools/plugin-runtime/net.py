"""Synchronous JS network binding. All traffic passes the public-only proxy."""
import base64,json,os,sys
from urllib.parse import urlsplit
import requests

def request(value):
    url=value['url']; options=value.get('options') or {}
    if urlsplit(url).scheme not in ('http','https'):
        raise ValueError('Unsupported URL scheme')
    proxy='http://127.0.0.1:'+os.environ['PUBLIC_PROXY_PORT']
    session=requests.Session();session.trust_env=False;session.max_redirects=4
    headers=options.get('headers') or {}
    body=options.get('body',options.get('data'))
    with session.request(str(options.get('method') or 'GET').upper(),url,headers=headers,data=body,
                         proxies={'http':proxy,'https':proxy},timeout=(4,8),stream=True,
                         allow_redirects=options.get('redirect',True) is not False) as r:
        chunks=bytearray()
        for chunk in r.iter_content(65536):
            chunks.extend(chunk)
            if len(chunks)>4_000_000:raise ValueError('Response too large')
        encoding=options.get('encoding') or (r.encoding if 'charset=' in r.headers.get('Content-Type','') else 'utf-8') or 'utf-8'
        content=base64.b64encode(chunks).decode() if options.get('buffer')==2 else chunks.decode(encoding,errors='replace')
        return {'code':r.status_code,'content':content,'headers':dict(r.headers),'url':r.url}
if __name__=='__main__':print(json.dumps(request(json.loads(sys.argv[1])),ensure_ascii=False))
