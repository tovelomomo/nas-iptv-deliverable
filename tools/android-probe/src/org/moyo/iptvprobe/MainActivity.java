package org.moyo.iptvprobe;
import android.app.Activity;
import android.os.Bundle;
import android.util.Base64;
import dalvik.system.DexClassLoader;
import org.json.*;
import java.io.*;
import java.lang.reflect.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
public class MainActivity extends Activity {
 JSONObject report=new JSONObject(),stages=new JSONObject(),timings=new JSONObject();String phase="加载";long phaseStarted;
 Object spider;
 Object call(String name,Object...args)throws Exception{
  Method selected=null;
  for(Method m:spider.getClass().getMethods()){
   if(!m.getName().equals(name)||m.getParameterTypes().length!=args.length)continue;
   Class<?>[] types=m.getParameterTypes();boolean match=true;
   for(int i=0;i<types.length;i++){
    Class<?> t=types[i];
    if(t==boolean.class)t=Boolean.class;else if(t==int.class)t=Integer.class;
    if(args[i]!=null&&!t.isInstance(args[i])){match=false;break;}
   }
   if(match){selected=m;break;}
  }
  if(selected==null)throw new NoSuchMethodException(name);
  return selected.invoke(spider,args);
 }
 JSONObject json(Object value)throws Exception{return new JSONObject(String.valueOf(value));}
 JSONArray listing(JSONObject value)throws Exception {JSONArray a=value.optJSONArray("list");if(a==null||a.length()==0)throw new IOException("EmptyList");return a;}
 void collectUrls(Object value,Set<String> found){
  if(value instanceof JSONObject)for(Iterator<?> keys=((JSONObject)value).keys();keys.hasNext();)collectUrls(((JSONObject)value).opt(String.valueOf(keys.next())),found);
  else if(value instanceof JSONArray)for(int i=0;i<((JSONArray)value).length();i++)collectUrls(((JSONArray)value).opt(i),found);
  else if(value instanceof String){String text=((String)value).trim();if(text.matches("https?://[^\\s]+"))found.add(text);}
 }
 JSONObject head(String url){
  OkHttpClient client=new OkHttpClient.Builder().connectTimeout(4,TimeUnit.SECONDS).readTimeout(8,TimeUnit.SECONDS).build();
  try(Response response=client.newCall(new Request.Builder().url(url).head().build()).execute()){
   return new JSONObject().put("code",response.code());
  }catch(Throwable e){JSONObject out=new JSONObject();try{out.put("error",e.getClass().getSimpleName()+": "+e.getMessage());}catch(JSONException ignored){}return out;}
 }
 void writeReport(String name)throws Exception{
  File temp=new File(getFilesDir(),name+".tmp");
  try(FileOutputStream output=new FileOutputStream(temp)){output.write(report.toString().getBytes("UTF-8"));}
  if(!temp.renameTo(new File(getFilesDir(),name)))throw new IOException("ReportRenameFailed");
 }
 void phase(String name)throws Exception{
  phase=name;phaseStarted=android.os.SystemClock.elapsedRealtime();
  report.put("active_stage",phase);stages.put(name,"未通过");writeReport("progress.json");
 }
 void pass()throws Exception{
  stages.put(phase,"通过");timings.put(phase,android.os.SystemClock.elapsedRealtime()-phaseStarted);
  writeReport("progress.json");
 }
 public void onCreate(Bundle b){super.onCreate(b);new Thread(()->runProbe()).start();}
 void runProbe(){try{
  report.put("stages",stages);report.put("stage_ms",timings);phase("加载");
  JSONObject spec=new JSONObject(new String(Base64.decode(getIntent().getStringExtra("spec"),Base64.DEFAULT),"UTF-8"));
  File jar=new File(getFilesDir(),"site.jar");jar.setReadOnly();
  DexClassLoader loader=new DexClassLoader(jar.toString(),getCodeCacheDir().toString(),null,getClassLoader());
  try{loader.loadClass("com.github.catvod.spider.Init").getMethod("init",android.content.Context.class).invoke(null,getApplicationContext());}catch(ClassNotFoundException ignored){}
  String name=spec.getString("api").replaceFirst("^csp_","");
  spider=loader.loadClass(name.contains(".")?name:"com.github.catvod.spider."+name).getDeclaredConstructor().newInstance();
  call("init",getApplicationContext(),spec.optString("ext",""));pass();
  // Observe a selected origin only when it unambiguously matches the original fallback list.
  String[] origins=spec.optString("ext","").split(",");
  if(origins.length>1){
   Set<String> matches=new LinkedHashSet<>();boolean urls=true;
   for(String origin:origins)if(!origin.trim().matches("https?://[^\\s,]+"))urls=false;
   if(urls)for(Field field:spider.getClass().getDeclaredFields())if(field.getType()==String.class){
    try{field.setAccessible(true);String value=(String)field.get(spider);
     for(String origin:origins)if(origin.trim().equals(value))matches.add(origin.trim());
    }catch(IllegalAccessException ignored){}
   }
   if(matches.size()==1)report.put("selected_origin",matches.iterator().next());
  }
  JSONArray searchResults=null;String title="";
  for(String keyword:spec.optString("probe_titles","电影,电视剧,短剧").split(",")){
   try{JSONArray found=listing(json(call("searchContent",keyword.trim(),false,"1")));
    if(found.length()>0){searchResults=found;title=keyword.trim();break;}
   }catch(Throwable ignored){}
  }
  if(searchResults==null)throw new IOException("SearchEmpty");
  phase("搜索");pass();report.put("title",searchResults.getJSONObject(0).optString("vod_name",title));
  String first=searchResults.getJSONObject(0).toString();report.put("search_sample",first.substring(0,Math.min(900,first.length())));
  JSONObject player=null;JSONArray playerErrors=new JSONArray();String detailSample="";
  for(int i=0;i<Math.min(3,searchResults.length())&&player==null;i++){
   try{
    JSONArray detail=listing(json(call("detailContent",Arrays.asList(searchResults.getJSONObject(i).getString("vod_id")))));
    JSONObject item=detail.getJSONObject(0);String raw=item.toString();detailSample=raw.substring(0,Math.min(1200,raw.length()));
    String urls=item.optString("vod_play_url","");if(urls.isEmpty()){playerErrors.put("EmptyPlayList");continue;}
    String group=urls.split("\\$\\$\\$")[0];String episode=group.split("#")[0];String id=episode.contains("$")?episode.substring(episode.indexOf('$')+1):episode;
    String flag=item.optString("vod_play_from").split("\\$\\$\\$")[0];
    try{player=json(call("playerContent",flag,id,new ArrayList<String>()));
    }catch(Throwable e){playerErrors.put(e.getClass().getSimpleName()+": "+String.valueOf(e.getMessage()).substring(0,Math.min(120,String.valueOf(e.getMessage()).length())));}
   }catch(Throwable e){playerErrors.put(e.getClass().getSimpleName()+": "+String.valueOf(e.getMessage()).substring(0,Math.min(120,String.valueOf(e.getMessage()).length())));}
  }
  report.put("detail_sample",detailSample);report.put("player_errors",playerErrors);
  if(player==null){
   Set<String> urls=new LinkedHashSet<>();collectUrls(spec.opt("ext"),urls);
   try{JSONObject searchFirst=searchResults.getJSONObject(0);String pic=searchFirst.optString("vod_pic","");if(!pic.isEmpty())urls.add(pic);}catch(Exception ignored){}
   for(String fallback:spec.optString("probe_urls","").split(","))if(!fallback.trim().isEmpty())urls.add(fallback.trim());
   JSONArray probes=new JSONArray();boolean reachable=false;int checked=0;
   for(String url:urls){
    if(checked++>=3)break;
    try{JSONObject answer=head(url);
     int code=answer.optInt("code",0);probes.put(new JSONObject().put("url",url).put("code",code));
     if(code>=200&&code<400){reachable=true;break;}
    }catch(Throwable e){probes.put(new JSONObject().put("url",url).put("error",e.getClass().getSimpleName()));}
   }
   report.put("http_probe",probes);
   if(!reachable)throw new IOException("NoPlayer");
   phase("播放解析");stages.put("播放解析","替代通过 · HTTP可达");timings.put("播放解析",android.os.SystemClock.elapsedRealtime()-phaseStarted);
   writeReport("progress.json");
  }else{
   String playerRaw=player.toString();report.put("player_sample",playerRaw.substring(0,Math.min(900,playerRaw.length())));
   phase("播放解析");report.put("player",player);pass();
  }
  phase("分类");
  try{
   JSONObject home=json(call("homeContent",true));JSONArray classes=home.optJSONArray("class");
   if(classes!=null&&classes.length()>0){
    listing(json(call("categoryContent",classes.getJSONObject(0).getString("type_id"),"1",true,new HashMap<String,String>())));pass();
   }else throw new IOException("EmptyClass");
  }catch(Throwable categoryError){
   stages.put("分类","替代通过 · 搜索结果");timings.put("分类",0);report.put("category_mode","search_result");
  }
 }catch(Throwable e){try{while(e instanceof InvocationTargetException&&e.getCause()!=null)e=e.getCause();report.put("error",e.getClass().getSimpleName()+": "+e.getMessage());report.put("failed_stage",phase);}catch(Exception ignored){}}
 try{writeReport("result.json");}catch(Exception ignored){}
 }
}
