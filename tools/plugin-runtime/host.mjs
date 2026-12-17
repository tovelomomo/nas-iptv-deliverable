// NAS host bindings for a CatVod ESM engine; executed only inside the container.
import fs from 'node:fs';
import vm from 'node:vm';
import {spawnSync} from 'node:child_process';
import {pathToFileURL} from 'node:url';
import * as html from './vendor/cheerio.mjs';
const send = value => process.stdout.write(JSON.stringify(value)+'\n');
console.log = console.warn = console.error = () => {};
globalThis.print = () => {};
globalThis.window = globalThis;
if (!globalThis.navigator) globalThis.navigator = {userAgent: 'Mozilla/5.0'};
for (const name of ['crypto-js.js','jsencrypt.js']) {
  vm.runInThisContext(fs.readFileSync('/input/runtime/vendor/'+name,'utf8'), {filename:name});
}
const saved = new Map();
globalThis.local = {
  get: (namespace,key) => saved.get(JSON.stringify([namespace,key])) || '',
  set: (namespace,key,value) => saved.set(JSON.stringify([namespace,key]),value),
  delete: (namespace,key) => saved.delete(JSON.stringify([namespace,key])),
};
globalThis.joinUrl = (base, relative) => {try{return new URL(relative,base).href;}catch{return relative;}};
globalThis.req = (url, options={}) => {
  const r=spawnSync('python',['-B','/input/runtime/net.py',JSON.stringify({url,options})],
    {encoding:'utf8',timeout:16000,maxBuffer:8500000});
  if(r.status!==0) throw new Error('NetworkRequestFailed');
  return JSON.parse(r.stdout);
};
function select(markup, expression) {
  const $=html.load(markup);
  let nodes=$.root();
  for(const part of expression.split('&&').filter(Boolean)) nodes=nodes.find(part.trim());
  return {$,nodes};
}
globalThis.pdfa = (markup,rule) => {
  const {$,nodes}=select(markup,rule);
  return nodes.toArray().map(node=>$.html(node));
};
globalThis.pdfh = (markup,rule) => {
  const segments=rule.split('&&');
  const field=segments.pop();
  const {$,nodes}=select(markup,segments.join('&&'));
  const node=nodes.first();
  if(field==='Text') return node.text().trim();
  if(field==='Html') return node.html() || '';
  return node.attr(field) || '';
};
globalThis.pd = (markup,rule,base) => joinUrl(base,pdfh(markup,rule));
globalThis.jsp = {pdfh,pdfa,pd};
const parse=value=>typeof value==='string'?JSON.parse(value):value;
const stages={};
async function check(name,fn,valid) {
  try {
    const value=parse(await fn());
    if(!valid(value)) throw new Error('EmptyOrInvalidResult');
    stages[name]='通过'; return value;
  } catch(e) {stages[name]='失败 · '+e.name+': '+e.message.slice(0,120);throw e;}
}
try {
  const spec=JSON.parse(fs.readFileSync('/input/spec.json','utf8'));
  const mod=await import(pathToFileURL('/input/'+spec.engine).href);
  const engine=mod.default || mod;
  for (const dep of spec.modules || []) {
    const exports=await import(pathToFileURL('/input/'+dep).href);
    for (const name of ['pako','jinja','gbkTool','NODERSA']) if (globalThis[name]===undefined && exports[name]!==undefined) globalThis[name]=exports[name];
  }
  await engine.init(spec.rule ? fs.readFileSync('/input/rule.js','utf8') : (spec.ext || {}));
  let results=null,title='';
  for(const keyword of String(spec.probe_titles||'电影,电视剧,短剧').split(',')) {
    try {
      const found=await engine.search(keyword.trim(),false,'1');
      if(found?.list?.length){results=found;title=keyword.trim();break;}
    } catch(e) {}
  }
  if(!results)throw new Error('SearchEmpty');
  stages['搜索']='通过';spec.search_mode=true;
  const media=[];
  for(const item of results.list.slice(0,2)) {
    try {
      const detail=parse(await engine.detail(String(item.vod_id)));
      const film=detail.list[0];
      if(!film?.vod_play_url)throw new Error('EmptyPlayList');
      const flag=String(film.vod_play_from || '').split('$$$')[0];
      const episode=String(film.vod_play_url).split('$$$')[0].split('#')[0];
      const token=episode.slice(episode.indexOf('$')+1);
      const played=parse(await engine.play(flag,token,[]));
      if(!played?.url || played.parse===1 || played.parse==='1') throw new Error('SniffingRequired');
      media.push({url:played.url,headers:played.header || {},title:item.vod_name});
    } catch(e) {media.push({error:e.name+': '+e.message.slice(0,120)});}
  }
  if(!media.some(row=>row.url))throw new Error('NoPlayableUrl');
  stages['播放']='通过 · 待解码';
  try {
    const home=await engine.home(true);
    const cls=(home.class || []).filter(v=>!/直播|儿童|少儿|歌曲|音乐|网盘|小说|课堂|相声|伦理/.test(v.type_name || ''));
    if(!cls.length)throw new Error('EmptyClass');
    const category=await engine.category(String(cls[0].type_id),'1',false,{});
    if(!category?.list?.length)throw new Error('EmptyList');
    stages['分类']='通过';
  } catch(e) {
    stages['分类']='替代通过 · 搜索结果';spec.category_mode='search_result';
  }
  send({stages,media});
} catch(e) {send({stages,media:[],error:e.name+': '+e.message.slice(0,120)});}
