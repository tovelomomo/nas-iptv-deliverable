package com.github.catvod.crawler;
/** Compatibility logging entrypoints; no device or NAS credentials are exposed. */
public final class SpiderDebug {
 public static void log(String s){android.util.Log.d("NASProbe",s==null?"":s);}
 public static void log(Object s){log(String.valueOf(s));}
 public static void log(Throwable s){log(String.valueOf(s));}
 public static void log(Exception s){log(String.valueOf(s));}
 public static void log(String tag,String value){log(tag+": "+value);}
 public static boolean isDebug(){return false;}
 public static void setDebug(boolean value){}
}
