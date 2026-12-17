"""Portable subset of the CatVod Python host API, without Android services."""
import json,base64,re
from urllib.parse import urljoin
import requests
from lxml import etree
class Spider:
    def __init__(self): self._cache={}
    def fetch(self,url,params=None,cookies=None,headers=None,timeout=10,**kwargs):
        return requests.get(url,params=params,cookies=cookies,headers=headers,timeout=timeout,**kwargs)
    def post(self,url,params=None,data=None,headers=None,timeout=10,**kwargs):
        return requests.post(url,params=params,data=data,headers=headers,timeout=timeout,**kwargs)
    def html(self,content):return etree.HTML(content)
    def cleanText(self,text):return re.sub(r'<[^>]+>','',str(text)).strip()
    def removeHtmlTags(self,text):return self.cleanText(text)
    def getCache(self,key):return getattr(self,'_cache',{}).get(key)
    def setCache(self,key,value):
        if not hasattr(self,'_cache'):self._cache={}
        self._cache[key]=value
    def delCache(self,key):getattr(self,'_cache',{}).pop(key,None)
    def log(self,*args,**kwargs):pass
    def getDependence(self):return []
    def getProxyUrl(self):raise RuntimeError('Android proxy service is unavailable in this runtime')
    def init(self,extend=''):pass
    def destroy(self):pass
