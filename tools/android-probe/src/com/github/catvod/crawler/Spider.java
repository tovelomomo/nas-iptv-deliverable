package com.github.catvod.crawler;
import android.content.Context;
import java.util.*;
/** Minimal independently implemented compatibility surface, not a TV client. */
public class Spider {
 protected Context context;
 public static okhttp3.Dns safeDns(){return okhttp3.Dns.SYSTEM;}
 public void init(Context c) throws Exception {context=c;}
 public void init(Context c,String ext) throws Exception {init(c);}
 public String homeContent(boolean filter) throws Exception {return "{}";}
 public String homeVideoContent() throws Exception {return "{}";}
 public String categoryContent(String tid,String pg,boolean filter,HashMap<String,String> ext)throws Exception{return "{}";}
 public String detailContent(List<String> ids)throws Exception{return "{}";}
 public String searchContent(String key,boolean quick)throws Exception{return "{}";}
 public String searchContent(String key,boolean quick,String pg)throws Exception{return searchContent(key,quick);}
 public String playerContent(String flag,String id,List<String> vip)throws Exception{return "{}";}
 public boolean isVideoFormat(String url){return false;}
 public boolean manualVideoCheck(){return false;}
 public Object[] proxyLocal(Map<String,String> params)throws Exception{return null;}
}
