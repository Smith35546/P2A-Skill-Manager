"use strict";

const $ = id => document.getElementById(id);
function node(tag, cls="", text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
const icons = {
  columns:"M3 4h18v16H3zM9 4v16m6-16v16",
  library:"M4 5v15m4-17v17m4-15v15m4-16 5 15",
  pulse:"M2 12h5l3-8 4 16 3-8h5",
  route:"M3 3h7v6H3zM14 15h7v6h-7zM6 9v6q0 3 3 3h5M14 6h6m-3-3 3 3-3 3",
  lock:"M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2",
  refresh:"M20 10a8 8 0 0 0-14-4L3 9m0-5v5h5M4 14a8 8 0 0 0 14 4l3-3m0 5v-5h-5",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
  filter:"M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm6 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
  download:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  right:"m9 5 7 7-7 7",left:"m15 5-7 7 7 7",close:"m6 6 12 12M6 18 18 6",
  info:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Zm-10 4v-5m0-3v-.1",
  check:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM8 12l3 3 5-6",
  clock:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 6v6l4 2",
  pause:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM10 9v6m4-6v6",
  boxes:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  code:"m7 7-5 5 5 5M17 7l5 5-5 5M14 4l-4 16",
  doc:"M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h6",
  design:"m4 16 12-12a2.8 2.8 0 0 1 4 4L8 20l-6 2zM14 6l4 4M4 16l4 4",
  book:"M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5Q16 3 12 6v14",
  shield:"m12 2 8 4v6q0 6-8 10-8-4-8-10V6zM8 12l3 3 5-6",
  bulb:"M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9zm1 4h4",
  layers:"M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
  sort:"m8 8 4-4 4 4m0 8-4 4-4-4",up:"m6 15 6-6 6 6",down:"m6 9 6 6 6-6",
  chart:"M3 3v18h18M8 16v-5m5 5V6m5 10V9",
  copy:"M9 9h12v12H9zM5 15H3V3h12v2"
};
function icon(id) {
  const s = document.createElementNS("http://www.w3.org/2000/svg","svg");
  s.setAttribute("class","ico"); s.setAttribute("viewBox","0 0 24 24"); s.setAttribute("aria-hidden","true");
  const path=document.createElementNS(s.namespaceURI,"path");
  path.setAttribute("d",icons[id] || icons.boxes); s.append(path); return s;
}
document.querySelectorAll("[data-icon]").forEach(e=>e.replaceWith(icon(e.dataset.icon)));
function button(label, cls, action, glyph) {
  const b=node("button",cls);
  if (glyph) b.append(icon(glyph));
  b.append(label); b.onclick=action; return b;
}
const fmt = n => typeof n === "number" && Number.isFinite(n) ? n.toLocaleString("en-US") : "未知";
function dateTime(iso, short=false) {
  if(!iso) return "未知";
  const t=new Date(iso);
  return Number.isFinite(t.getTime()) ?
    t.toLocaleString("sv-SE",{hour12:false}).slice(short?11:0,19) : "未知";
}
function tag(label, color="", withDot=false){
  const e=node("span","tag "+color);
  if(withDot) e.append(node("i","dot"));
  e.append(label); return e;
}
const statusTag = s => tag(s, ({"已批准":"ok","待审核":"wait","暂缓":"hold","已排除":"problem"})[s]||"hold",true);
const meta = (label,data) => {
  const s=node("div"); s.append(node("span","caption",label),node("b","",data)); return s;
};
function note(text) {
  const p=node("p","note"); p.append(icon("info"), node("span","",text)); return p;
}
function select(label, all, values, chosen, change) {
  const s=node("select"); s.setAttribute("aria-label",label);
  if(all) s.add(new Option(all,""));
  for(const option of values) s.add(new Option(option,option));
  s.value=chosen; s.classList.toggle("active",!!all && !!chosen);
  s.onchange=()=>{s.classList.toggle("active",!!all && !!s.value);change(s.value)};
  return s;
}
function exportCSV(file,headers,rows) {
  const csv=[headers,...rows].map(row=>row.map(value=>{
    let v=Array.isArray(value)?value.join("、"):String(value??"");
    if(/^\s*[=+\-@]/.test(v)) v="'"+v;
    return '"'+v.replaceAll('"','""')+'"';
  }).join(",")).join("\r\n");
  const a=node("a");a.href=URL.createObjectURL(new Blob(["\uFEFF",csv],{type:"text/csv;charset=utf-8"}));
  a.download="P2A-"+file+".csv";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
function drawer(context,title) {
  $("detail-context").textContent=context;$("detail-title").textContent=title;
  const body=$("detail-body");body.replaceChildren();
  if(!$("details").open)$("details").showModal();
  $("details").scrollTop=0;return body;
}
function detailSection(heading, fields) {
  const body=$("detail-body"), dl=node("dl");
  if(heading) body.append(node("h3","",heading));
  for(const [key,val] of fields){
    const dd=node("dd");
    if(Array.isArray(val) && val.length) {
      const ul=node("ul");
      for(const item of val)ul.append(node("li","",item));
      dd.append(ul);
    }else if(typeof val==="string" && val.startsWith("https://github.com/")){
      const a=node("a","","查看 GitHub 原文 ↗");a.href=val;a.target="_blank";a.rel="noopener noreferrer";dd.append(a);
    }else dd.textContent=(val===0||val)?String(val):"—";
    dl.append(node("dt","",key),dd);
  }
  body.append(dl);
}
$("close").onclick=()=>$("details").close();
$("details").addEventListener("click", e=>{
  if(e.target===$("details") && e.clientX<$("details").getBoundingClientRect().left)$("details").close();
});

const collator = new Intl.Collator("zh-CN",{numeric:true,sensitivity:"base"});
function sortingHead(table, names, state, redraw) {
  const tr=node("tr");
  names.forEach((n,i)=>{
    const th=node("th"); th.scope="col";
    if(n) {
      const active=state.order===i;
      if(active) th.setAttribute("aria-sort",state.asc?"ascending":"descending");
      th.append(button(n,"",()=>{
        state.asc=!active||!state.asc;state.order=i;state.page=1;redraw();
      }, !active?"sort":state.asc?"up":"down"));
    }
    tr.append(th);
  });
  table.tHead.replaceChildren(tr);
}
function sortedRows(rows,state,field) {
  if(state.order<0) return rows;
  return rows.sort((a,b)=>(state.asc?1:-1)*collator.compare(
    String(field(a,state.order)??""),String(field(b,state.order)??"")));
}
function td(tr,x,cls=""){
  const cell=node("td",cls); cell.append(x??"—");tr.append(cell);return cell;
}
function emptyRow(body,span,text) {
  const tr=node("tr"), cell=td(tr,text,"empty");cell.colSpan=span;body.append(tr);
}

const labels = {status:"准入状态",pool:"能力池",trigger:"触发方式",scope:"动态范围",
  function:"功能分类",category:"正式分类",physical:"登记状态",name:"Skill 名称",summary:"主要用途",source:"来源",id:"稳定 ID"};
const filters=["status","pool","trigger","function","scope","category","physical"];
const cols=["name","function","pool","trigger","scope","status"];
const compactCols=["name","summary","function","status"];
const profileNames={summary:"摘要",when_to_use:"适用场景",when_not_to_use:"不适用场景",limitations:"调用限制",
  dependencies:"依赖",expected_output:"预期产出",capabilities:"能力",scope:"档案范围",tags:"标签"};
const lib={rows:[],matches:[],filters:{},term:"",page:1,size:20,order:-1,asc:true,detailed:false};
function viewRecord(r) {
  const body=drawer("当前登记  /  "+r.function,r.name);
  const chips=node("div","chips");
  chips.append(statusTag(r.status),tag("登记"+r.physical),tag(r.visible?"共享目录可见":"共享目录不可见",r.visible?"purple":"hold"));
  body.append(chips,node("p","drawer-summary",r.profile.summary || "未取得当前能力摘要。"));
  if(r.manage) window.manageSkill?.(body,r);
  detailSection("登记与准入",["source","category","scope","pool","trigger","id"].map(k=>[labels[k],r[k]]));
  detailSection("能力档案",[["档案校验",r.freshness],...Object.entries(profileNames).slice(1).map(([k,v])=>[v,r.profile[k]])]);
  if(Object.keys(r.audit).length) {
    detailSection("上次治理记录",Object.entries(r.audit));
    body.append(note("能力池、功能及触发方式是治理标注。来源和附件为上次验收结果。"+
      (r.manage?"可管理项在预览和提交时重新核对原生来源。":"本次未重新读取 Skill 文件。")));
  }
}
const glyphs={"工程与交付":["code","purple"],"文档与协作":["doc","sky"],"安全与验证":["shield","teal"],
  "调研与核验":["search","sky"],"界面与交互":["design","rose"],"思维与决策":["bulb","orange"],
  "学习与教学":["book","teal"],"视听与创作":["design","purple"],"表达与运营":["pulse","rose"]};
function buildOverview(){
  const overview=$("overview"); overview.replaceChildren();
  for(const [label,stat,glyph] of [["登记总数","","layers"],["已批准","已批准","check"],["待审核","待审核","clock"],["暂缓","暂缓","pause"]]){
    const b=button("","status-card",()=>{
      if(!stat) resetLibrary();
      else applyOne("status",stat);
    });
    b.dataset.status=stat;
    const name=node("span"); name.append(icon(glyph),label);
    const n=stat?lib.rows.filter(r=>r.status===stat).length:lib.rows.length;
    b.append(name,node("b","",fmt(n)));b.title=stat?"筛选"+stat+"的 Skill":"查看全部登记";
    overview.append(b);
  }
  const dist=node("div","distribution"), track=node("div","track"), legend=node("div","legend");
  const tones={"专业":"#aa9aff","通用":"#73d9d0","日常":"#ffc078","未标注":"#c2cae8"};
  for(const key of new Set([...Object.keys(tones),...lib.rows.map(x=>x.pool)])){
    const n=lib.rows.filter(x=>x.pool===key).length;
    if(!n)continue;
    const line=node("i"), b=button("","",()=>applyOne("pool",key));
    line.style.flexGrow=n;
    for(const part of [line,b])part.style.setProperty("--series",tones[key]||"#d0d7ea");
    b.dataset.pool=key;b.append(node("i","dot"),key,node("b","",n));
    b.title="筛选"+key+"能力池";legend.append(b);track.append(line);
  }
  dist.append(node("span","","能力池分布"),track,legend);overview.append(dist);
}
function applyOne(key,val) {
  lib.filters[key]=lib.filters[key]===val?"":val;lib.page=1;buildFilters();renderLibrary();
}
function buildFilters() {
  $("filters").replaceChildren();$("extra").replaceChildren();
  filters.forEach((key,i)=>{
    const values=[...new Set(lib.rows.map(r=>r[key]))];
    const s=select(labels[key],["全部准入状态","全部能力池","全部触发方式"][i]||labels[key]+" · 全部",values,
      lib.filters[key]||"",v=>{lib.filters[key]=v;lib.page=1;renderLibrary()});
    $(i===0?"filters":"extra").append(s);
  });
}
function resetLibrary(){
  Object.assign(lib,{filters:{},term:"",page:1,order:-1,asc:true});
  $("search").value="";$("extra").hidden=true;$("more").setAttribute("aria-expanded","false");
  buildFilters();renderLibrary();
}
function renderLibrary(){
  const table=$("skills"), body=table.tBodies[0];
  const fields=lib.detailed?cols:compactCols;
  table.classList.toggle("compact",!lib.detailed);
  $("density").querySelector("span").textContent=lib.detailed?"精简列表":"详细列表";
  $("overview").querySelectorAll("[data-status]").forEach(b=>b.setAttribute("aria-pressed",String((lib.filters.status||"")===b.dataset.status)));
  $("overview").querySelectorAll("[data-pool]").forEach(b=>b.setAttribute("aria-pressed",String(lib.filters.pool===b.dataset.pool)));
  const active=filters.slice(1).filter(k=>lib.filters[k]);
  $("more").classList.toggle("active",!!active.length);
  $("more-label").textContent=active.length?"筛选 · "+active.length:"筛选";
  $("more").title=active.map(k=>labels[k]+" · "+lib.filters[k]).join("\n")||"按能力池、触发方式等筛选";
  $("reset").hidden=!lib.term&&!active.length&&!lib.filters.status&&lib.order<0;
  lib.matches=sortedRows(lib.rows.filter(r=>filters.every(k=>!lib.filters[k]||lib.filters[k]===r[k])&&
     (!lib.term||r.keywords.includes(lib.term))),lib,(r,i)=>r[fields[i]]);
  const results=lib.matches.length, pages=Math.max(1,Math.ceil(results/lib.size));
  lib.page=Math.min(lib.page,pages);
  $("count").textContent="共 "+results+" 项"; $("page").textContent=lib.page+" / "+pages;
  $("prev").disabled=lib.page<=1;$("next").disabled=lib.page>=pages;
  $("export").disabled=!results;
  sortingHead(table,[...fields.map(c=>labels[c]),""],lib,renderLibrary);
  body.replaceChildren();
  for(const r of lib.matches.slice((lib.page-1)*lib.size,lib.page*lib.size)){
    const tr=node("tr","clickable"); tr.onclick=()=>viewRecord(r);
    const cell=node("div","name-cell"), [glyph,tone]=glyphs[r.function]||["boxes","sky"];
    const g=node("span","glyph "+tone);g.append(icon(glyph));
    const text=node("div"), name=button(r.name,"name");
    name.setAttribute("aria-label","查看 "+r.name);
    const sub=r.duplicate?r.source:r.summary;
    text.append(name,node("span","caption"+(r.duplicate?" same-name":""),sub));text.title=r.name+"\n"+sub;
    cell.append(g,text);
    td(tr,cell);
    if(lib.detailed){
      td(tr,r.function);td(tr,r.pool);td(tr,r.trigger);td(tr,r.scope);
    }else{
      const purpose=node("span","purpose",r.summary);purpose.title=r.summary;
      td(tr,purpose);td(tr,r.function);
    }
    const state=td(tr,statusTag(r.status));
    if(!r.enabled)state.append(node("small","caption","登记已禁用"));
    const arrow=node("span","chevron");arrow.append(icon("right"));td(tr,arrow);
    body.append(tr);
  }
  if(!results)emptyRow(body,fields.length+1,"没有符合条件的 Skill。请调整关键词或重置筛选。");
}
function showLibrary(data) {
  $("version").textContent="v"+($("version").dataset.desktop||data.version);
  $("version").title="管理器核心 "+data.version;
  $("library-content").hidden=!!data.setup;
  $("library-content").querySelector(".manage-result")?.remove();
  $("setup").hidden=!data.setup;
  $("setup").replaceChildren();
  if(data.setup)return window.setupLibrary(data.setup);
  const names=new Map();
  for(const r of data.skills) names.set(r.name,(names.get(r.name)||0)+1);
  lib.rows=data.skills.map(r=>({...r,summary:r.profile.summary||"未填写用途",duplicate:names.get(r.name)>1,physical:r.enabled?"已启用":"已禁用",
    keywords:[r.id,r.name,r.source,r.function,r.category,...Object.values(r.profile)].flat().join(" ").toLowerCase()}));
  for(const key of filters) if(!lib.rows.some(r=>r[key]===lib.filters[key]))delete lib.filters[key];
  $("library-warning").hidden=data.ledger;
  $("library-warning").textContent="未加载本机治理台账。可查看登记与准入状态，变更需要本机审批依据。";
  buildOverview();buildFilters();renderLibrary();
}
$("search").oninput=e=>{lib.term=e.target.value.trim().toLowerCase();lib.page=1;renderLibrary()};
$("more").onclick=()=>{$("extra").hidden=!$("extra").hidden;$("more").setAttribute("aria-expanded",String(!$("extra").hidden))};
$("reset").onclick=resetLibrary;
$("density").onclick=()=>{
  const key=(lib.detailed?cols:compactCols)[lib.order];
  lib.detailed=!lib.detailed;
  lib.order=(lib.detailed?cols:compactCols).indexOf(key);renderLibrary();
};
for(const [id,d] of [["prev",-1],["next",1]])$(id).onclick=()=>{
  lib.page+=d;renderLibrary();window.scrollTo(0,0);
};
$("export").onclick=()=>{
  const keys=[...cols,"category","physical","source","id"];
  exportCSV("当前登记",[...keys.map(k=>labels[k]),"共享目录可见",...Object.values(profileNames)],
    lib.matches.map(r=>[...keys.map(k=>r[k]),r.visible?"是":"否",...Object.keys(profileNames).map(k=>r.profile[k])]));
};

// Keep data in this window only. The historical report is requested when first opened.
let view="library", item="library", mode="plugin";
const seen={}, loading=new Set();
const links=[...document.querySelectorAll("[data-view]")];
function setTime() {
  const info=seen[item];
  $("asof").textContent=info?(item==="history"?"归档于 "+dateTime(info.recorded):"读取于 "+dateTime(info.asof,true)):"";
  $("refresh").setAttribute("aria-busy",String(loading.has(item)));
}
async function load(which) {
  if(loading.has(which)||which==="demo")return;
  loading.add(which);setTime();
  try{
    const response=await fetch("api/"+which,{cache:"no-store"});
    if(!response.ok)throw new Error("source");
    const data=await response.json();
    seen[which]=data;
    if(which==="library")showLibrary(data);
    if(which==="history")showHistory(data);
    if(which==="monitor"&&item==="monitor")showMonitor(data);
    if(item===which)$("problem").hidden=true;
    return data;
  }catch(err){
    if(item===which){
      $("problem").hidden=false;
      $("problem").textContent=({library:"正式登记库",monitor:"监测记录",history:"历史验收文件"})[which]+
        "读取失败。"+(seen[which]?"下方保留上一次读取的内容。":which==="library"?
        "请核对管理目录和 paths.json。已有目录或自定义配置时，不会新建、覆盖或迁移数据库。":"请检查本机数据源后点击刷新。");
    }
    if(!(err.message==="source"||err.message==="Failed to fetch"))console.error(err);
  }finally{
    loading.delete(which);setTime();
  }
}
function switchTo(which) {
  item=which;view=which==="history"?"library":which;
  for(const b of links){
    if(b.dataset.view===view)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
  }
  for(const name of ["library","history","monitor","demo"])$(name).hidden=name!==which;
  $("title").textContent=({library:"Skill 库",monitor:"运行监测",demo:"调度演示"})[view];
  $("fresh").hidden=which==="demo";$("problem").hidden=true;
  const sub=$("subnav");sub.replaceChildren();
  if(view==="library"){
    for(const [key,label] of [["library","当前登记"],["history","历史验收"]]){
      const b=button(label,"",()=>switchTo(key));b.setAttribute("aria-pressed",String(key===item));sub.append(b);
    }
  }else if(view==="monitor"){
    for(const [key,label] of [["plugin","插件用量"],["session","会话与诊断"]]){
      const b=button(label,"",()=>{
        mode=key;for(const x of sub.children)x.setAttribute("aria-pressed",String(x===b));
        if(seen.monitor)showMonitor(seen.monitor);
      });b.setAttribute("aria-pressed",String(key===mode));sub.append(b);
    }
  }else demoMenu(sub);
  window.scrollTo(0,0);
  setTime();if(!seen[which]||which==="monitor")load(which);
}
links.forEach(b=>b.onclick=()=>switchTo(b.dataset.view));
$("refresh").onclick=()=>load(item);
document.addEventListener("keydown",e=>{
  if(e.key==="/"&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!$("details").open&&
    !e.target.matches("input,select,textarea")&&["history","library"].includes(item)){
    e.preventDefault(); $(item==="history"?"audit-search":"search")?.focus();
  }
});
const channel = new EventSource("window");
channel.onerror=()=>{$("connection").hidden=false};
channel.onopen=()=>{$("connection").hidden=true};
channel.onmessage=e=>{
  if(e.data==="changed"&&item==="monitor"&&!document.hidden)load("monitor");
};
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&item==="monitor")load("monitor")});
document.addEventListener("DOMContentLoaded",()=>switchTo("library"));


const audit={key:"桌面验收",query:"",filters:{},order:-1,asc:true,detailed:false,more:false};
const summaries={
  "中央库":[0,1,2,3,4], "库外候选":[0,1,2,3,5], "桌面验收":[0,1,2,6,9],
  "效率复验":[0,1,2,6,7], "请求分解":[0,1,2,3,8], "调用明细":[0,3,4,5,8],
  "沿用样本":[0,1,2,6,7], "来源处置":[0,1,2,3,7], "附件恢复":[0,2,5,6,7],
  "原生限制":[0,1,2,3,4]
};
function makeGrid(label,cls="") {
  const table=node("table","grid "+cls);table.setAttribute("aria-label",label);
  table.createTHead();table.createTBody();return table;
}
function showHistory({data,config}){
  const area=$("history");area.replaceChildren();
  if(!Object.keys(data).length){
    area.append(note("本机未提供历史验收报告。当前登记和运行监测仍可单独查看。"));
    return;
  }
  if(!data[audit.key])audit.key=Object.keys(data)[0];
  const [columns,...rows]=data[audit.key];
  const [n,indices,hint]=config[audit.key];
  const minimal=summaries[audit.key]||Array.from({length:Math.min(n,5)},(_,i)=>i);
  const shown=audit.detailed?Array.from({length:n},(_,i)=>i):minimal;
  const banner=node("div","sheet audit-intro"), selector=node("div","section-head");
  const left=node("div","chips"), count=node("strong","audit-count");
  const choose=name=>{
    Object.assign(audit,{key:name,query:"",filters:{},order:-1,asc:true,more:false,detailed:false});
    showHistory(seen.history);
  };
  left.append(node("span","kicker","验收明细"),select("验收明细","",Object.keys(data),audit.key,choose),count);
  selector.append(left,tag("历史快照 · "+Object.keys(data).length+" 组","purple"));
  banner.append(selector,node("p","",hint));area.append(banner);
  const sheet=node("div","sheet audit"), toolbar=node("div","toolbar"), box=node("label","search");
  const input=node("input");input.type="search";input.autocomplete="off";input.id="audit-search";
  input.setAttribute("aria-label","搜索验收记录");input.placeholder="搜索当前明细的全部字段";input.value=audit.query;
  box.append(icon("search"),input);toolbar.append(box);
  const selectors=node("div","filters extra");
  selectors.id="archive-filters";
  const more=button("筛选","outline",()=>{audit.more=!audit.more;showFilters()},"filter");
  more.setAttribute("aria-label","更多筛选");more.setAttribute("aria-controls",selectors.id);
  function showFilters(){
    selectors.hidden=!audit.more;
    more.setAttribute("aria-expanded",String(audit.more));
    const total=indices.slice(1).filter(i=>audit.filters[i]).length;
    more.replaceChildren(icon("filter"),total?"筛选 · "+total:"筛选");
  }
  for(const idx of indices){
    const options=[...new Set(rows.map(r=>String(r[idx]??"")))].filter(Boolean);
    (idx===indices[0]?toolbar:selectors).append(select(columns[idx],columns[idx]+" · 全部",options,audit.filters[idx]||"",
      v=>{audit.filters[idx]=v;draw()}));
  }
  const scroll=node("div","scroll"), table=makeGrid("验收明细表"), body=table.tBodies[0];
  const download=button("导出 CSV","plain",()=>exportCSV(audit.key,columns,filtered),"download");
  const tools=node("div","tools");
  if(n>minimal.length)tools.append(button(audit.detailed?"精简列表":"详细列表","plain",()=>{
    const prev=shown[audit.order];
    audit.detailed=!audit.detailed;
    audit.order=audit.detailed?(prev??-1):minimal.indexOf(prev);showHistory(seen.history);
  },"columns"));
  tools.append(download);
  if(indices.length>1)toolbar.append(more);
  const reset=button("重置","plain",()=>choose(audit.key));
  toolbar.append(reset,tools);
  table.classList.toggle("summary",!audit.detailed);
  scroll.append(table);sheet.append(toolbar,selectors,scroll);area.append(sheet,note("历史明细保留验收时的统计口径。点击任意记录查看全部字段，导出包含当前筛选的所有记录。"));
  input.oninput=()=>{audit.query=input.value;draw()};
  let filtered;
  function draw(){
    const q=audit.query.trim().toLowerCase();
    showFilters();
    reset.hidden=!q&&!indices.some(i=>audit.filters[i])&&audit.order<0;
    filtered=sortedRows(rows.filter(row=>indices.every(i=>!audit.filters[i]||String(row[i])===audit.filters[i])
      &&(!q||row.join(" ").toLowerCase().includes(q))),audit,(r,i)=>r[shown[i]]);
    count.textContent="共 "+filtered.length+" 条";download.disabled=!filtered.length;
    sortingHead(table,shown.map(i=>columns[i]),audit,draw);
    body.replaceChildren();scroll.scrollTop=0;
    for(const row of filtered){
      const tr=node("tr","clickable");
      tr.onclick=()=>{
        drawer("历史验收  /  "+audit.key,String(row[0]));
        detailSection("",columns.map((k,i)=>[k,row[i]]));
      };
      shown.forEach(i=>{
        const value=row[i];
        const el=i===0?button(String(value??"—"),"audit-name"):node("div","clamp",value??"—");
        if(i>0 && /不可读|未完成|待审核|部分失败|阻断|缺口|暂缓|^0\//.test(String(value)))el.classList.add("flag");
        if(typeof value==="string"&&value.length>45)el.title=value.slice(0,220);
        td(tr,el);
      });
      body.append(tr);
    }
    if(!filtered.length)emptyRow(body,shown.length,"没有匹配的历史记录。请调整关键词或筛选条件。");
  }
  const widths=shown.map(i=>{
    const longest=Math.max(columns[i].length,...rows.map(r=>String(r[i]??"").length));
    return i===0?208:Math.min(290,Math.max(112,48+Math.max(columns[i].length+2,longest)*14));
  });
  const width=widths.reduce((a,b)=>a+b,0);
  for(const w of widths){
    const col=node("col");col.style.width=audit.detailed?w+"px":(w/width*100)+"%";
    table.insertBefore(col,table.tHead);
  }
  draw();
}


const ops={search:"检索",body:"正文读取",attachment:"附件读取",catalog:"目录查询"};
const chartLabels={calls:"调用次数",content_tokens:"逻辑参考",wire_tokens:"完整帧"};
const plView={unit:"calls",op:"",day:"",open:false};
function metrics(values){
  const band=node("div","dark metrics");
  for(const [name,value,glyph] of values){
    const stat=node("div","metric"), row=node("div","metric-label");row.append(icon(glyph),name);
    stat.append(row,node("div","value",typeof value==="string"?value:fmt(value)));band.append(stat);
  }
  return band;
}
function infoList(pairs) {
  const dl=node("dl","facts");
  for(const [key,val] of pairs)dl.append(node("dt","",key),node("dd","",typeof val==="number"?fmt(val):(val??"未知")));
  return dl;
}
function box(title) {
  const el=node("section","sheet info-box");
  el.append(node("h2","",title));return el;
}
function dataGrid(names,rows,cls) {
  const wrap=node("div","scroll"), table=makeGrid(names[0]+"明细",cls),head=node("tr");
  for(const name of names)head.append(node("th","",name));table.tHead.append(head);
  for(const row of rows){
    const tr=node("tr");
    for(const x of row)td(tr,x);
    table.tBodies[0].append(tr);
  }
  if(!rows.length)emptyRow(table.tBodies[0],names.length,"当前范围没有可显示的观测记录。");
  wrap.append(table);return wrap;
}
function showMonitor(data) {
  const area=$("monitor");
  const offsets=[...area.querySelectorAll(".scroll,.chart-wrap")].map(e=>[e.scrollLeft,e.scrollTop]);
  const prior=area.contains(document.activeElement)?document.activeElement:null;
  area.replaceChildren();
  if(mode==="plugin") renderPlugin(area,data.plugin);
  else renderSession(area,data);
  area.querySelectorAll(".scroll,.chart-wrap").forEach((e,i)=>{
    const old=offsets[i];
    e.scrollTo(old?.[0]??(e.matches(".chart-wrap")?e.scrollWidth:0),old?.[1]??0);
  });
  if(prior) {
    const next=[...area.querySelectorAll("button,select")].find(e=>e.tagName===prior.tagName&&
      (prior.ariaLabel?e.ariaLabel===prior.ariaLabel:e.textContent===prior.textContent));
    next?.focus({preventScroll:true});
  }
}
function renderPlugin(area,p){
  if(!p){area.append(node("p","warning","插件用量不可读。请检查目录或既有监测库。"));return}
  const q=p.quality, groups=p.groups, days=[...new Set(groups.map(r=>r.day))].sort();
  const allDays=days.length?days[0]+" 至 "+days.at(-1)+"  ·  UTC":"未观测到记录";
  const range=node("div","section-head source-line");
  range.append(node("span","","共享目录  /  "+allDays),tag("仅查询已有记录","purple"));
  area.append(range,metrics([["插件调用",p.calls,"route"],["逻辑参考 Token",p.content_tokens,"doc"],
    ["完整帧参考 Token",p.wire_tokens,"layers"],["重复读取标记",p.repeated_reads,"copy"]]));
  const layout=node("div","monitor-layout");
  const trend=node("section","sheet info-box"), head=node("div","section-head"), toggles=node("div","segment"),
    chart=node("div","columns"), chartWrap=node("div","chart-wrap"), chartHint=node("p","chart-hint");
  chartWrap.append(chart);head.append(node("h2","","每日用量"),toggles);trend.append(head,chartWrap,chartHint);
  const quality=box("采集质量");
  quality.append(infoList([["记录完整性",q.complete===false?"有缺失":p.calls?"覆盖范围未知":"未观测"],
    ["队列拒绝",q.queue_rejections],["写入失败",q.write_failures],["未计数调用",q.uncounted_calls],
    ["错误返回",p.errors],["完整响应字节",p.response_bytes],["参考编码",p.encoding||"未计数"]]));
  layout.append(trend,quality);
  area.append(layout,note("逻辑参考只计返回内容，完整帧参考包括整个 MCP 响应。两者不能相加，也不能换算为模型实际输入或订阅消耗。重复标记需结合任务判断。"));
  const names=new Map((seen.library?.skills||[]).map(s=>[s.id,s.name]));
  const sheet=node("section","sheet breakdown"), controls=node("div","section-head"), options=node("div","filters"),
    table=node("div","monitor-table");
  const operation=select("按操作筛选","全部操作",Object.values(ops),plView.op,v=>{plView.op=v;drawTable()});
  if(!days.includes(plView.day))plView.day="";
  const day=select("按观测日期筛选","全部日期",days.slice().reverse(),plView.day,v=>{plView.day=v;drawChart();drawTable()});
  const toggle=button("","plain",()=>expand(!plView.open));
  toggle.setAttribute("aria-controls","daily-table");table.id="daily-table";
  function expand(open){
    plView.open=open;
    options.hidden=table.hidden=!open;
    toggle.setAttribute("aria-expanded",String(open));
    toggle.replaceChildren(open?"收起明细":"展开明细",icon(open?"up":"down"));
  }
  options.append(day,operation);
  controls.append(node("h2","","调用明细"),options,toggle);sheet.append(controls,table);area.append(sheet);
  expand(plView.open);
  function drawTable(){
    const rows=groups.filter(r=>(!plView.day||r.day===plView.day)&&(!plView.op||ops[r.operation]===plView.op));
    table.replaceChildren(dataGrid(["日期 (UTC)","操作","Skill","调用","重复","错误","逻辑参考","完整帧参考"],
      rows.map(g=>{
        const name=node("span","",g.skill_id?(names.get(g.skill_id)||g.skill_id):"—");
        if(g.skill_id)name.title=g.skill_id;
        return [g.day,ops[g.operation],name,...["calls","repeated_reads","errors","content_tokens","wire_tokens"].map(k=>fmt(g[k]))];
      }),"numbers"));
  }
  function drawChart(){
    chart.replaceChildren();
    for(const b of toggles.children)b.setAttribute("aria-pressed",String(b.dataset.unit===plView.unit));
    if(!days.length){chart.append(node("p","empty","没有可见的插件用量记录。"));return}
    const series=days.slice(-31).map(d=>{
      const daily=groups.filter(g=>g.day===d).map(g=>g[plView.unit]);
      return {d,val:daily.every(Number.isFinite)?daily.reduce((a,b)=>a+b,0):null};
    });
    const max=Math.max(1,...series.map(x=>x.val||0));
    const suffix=plView.unit==="calls"?" 次":" Token";
    for(const {d,val} of series){
      const b=button("","bar",()=>{
        day.value=plView.day===d?"":d;expand(true);day.onchange();
      });
      b.setAttribute("aria-pressed",String(d===plView.day));
      b.setAttribute("aria-label",d+" "+chartLabels[plView.unit]+" "+fmt(val)+suffix);
      b.title=d+"　"+fmt(val)+suffix+"　点击筛选当天明细";
      const col=node("div","bar-inner"), line=node("i");
      line.style.height=val===null?"0%":(val/max*100)+"%";
      col.append(line);
      const amount=val===null?"—":(val>=10000?(val/1000).toFixed(1)+"k":fmt(val));
      b.append(node("span","bar-value",amount),col,node("span","bar-label",d.slice(5).replace("-","/")));chart.append(b);
    }
    chartHint.textContent="最近 "+series.length+" 个有记录日期（UTC）。点选柱形查看当天明细。";
  }
  for(const [key,name] of Object.entries(chartLabels)){
    const b=button(name,"",()=>{plView.unit=key;drawChart()});b.dataset.unit=key;toggles.append(b);
  }
  drawChart();drawTable();
}
function renderSession(area,{session:s,diagnostic:d,quota,runtime}){
  if(s){
    const total=s.observed_cumulative||{},delta=s.interval||{},ctx=s.context;
    const details=node("div","section-head source-line");
    details.append(node("span","","授权流 "+s.stream+"  /  "+({root:"根会话",child:"子会话",unknown:"来源未知"})[s.origin]+"  /  最后采样 "+dateTime(s.cumulative_sampled_at)),
       tag("既有观测 · 非当前对话","wait"));
    const pct=n=>typeof n==="number"?n.toFixed(1)+"%":"未知";
    area.append(details,metrics([["累计 Token",total.total_tokens,"layers"],["区间 Token",delta.total_tokens,"chart"],
      ["累计缓存命中率",pct(total.cache_hit_percent),"pulse"],["上下文占用",pct(ctx.used_percent),"doc"]]));
    const spread=node("div","monitor-layout");
    const session=box("会话区间用量");
    session.append(node("p","chart-hint","按增量观测日期统计，最多展示最近 31 个有记录日期。"));
    session.append(dataGrid(["日期 (UTC)","总 Token","输入","输出"],
      s.trend.map(r=>[r.date,fmt(r.total_tokens),fmt(r.input_tokens),fmt(r.output_tokens)]),"session-grid"));
    const amount=node("div","amounts");
    for(const [label,key] of [["缓存输入","cached_input_tokens"],["非缓存输入","uncached_input_tokens"],["输出","output_tokens"],["其中推理","reasoning_output_tokens"]])
      amount.append(meta(label,fmt(delta[key])));
    session.append(amount);
    const status=box("会话观测");
    status.append(infoList([["压缩记录",s.compactions_observed],["请求样本",s.confirmed_request_samples],
      ["上下文依据",ctx.used_percent==null?"未知":ctx.estimated?"估算":"日志快照"],
      ["采集覆盖",s.quality.counter_discontinuity?"计数出现断点":s.quality.capture_status==="observed"?"已观测，覆盖未知":"未观测到 Token"],
      ["采集记录时间",dateTime(runtime?.last_update)],["当时采集状态",({running:"运行中",stopped:"已停止",starting:"正在启动",unavailable:"不可用"})[runtime?.state]||"未知"]]));
    spread.append(session,status);area.append(spread);
  }else area.append(node("p","warning","没有可读取的 deployment 授权流。未启动采集或新增授权。"));
  const extra=node("div","monitor-layout");
  const diagnostics=box("独立诊断样本");
  if(d){
    const a=d.observed,q=d.quality;
    const amounts=node("div","amounts");
    amounts.append(meta("检索",fmt(a.searches)),meta("正文读取",fmt(a.body_reads)),meta("附件读取",fmt(a.attachment_reads)),meta("处理耗时",fmt(a.duration_ms)+" ms"));
    diagnostics.append(amounts,infoList([["响应字节",a.response_bytes],["观测序号缺口",q.missing_sequence_observed],
      ["已报告队列拒绝",q.queue_rejections_observed],["样本文件更新",dateTime(d.modified)]]));
  }else diagnostics.append(note("独立诊断样本不可读。"));
  const account=box("历史额度观测");
  if(quota?.windows.length){
    account.append(infoList([["观测时间",dateTime(quota.asof)],...quota.windows.map(w=>[
      ({300:"5 小时",10080:"7 天"})[w.minutes]||w.minutes+" 分钟",w.remaining==null?"已过重置时间，当前未知":"当时剩余 "+w.remaining+"%"])]));
  }else account.append(note("暂无本机已记录的额度。"));
  account.append(note("仅读取已保存的额度观测，不向账户发起查询。"));
  extra.append(diagnostics,account);area.append(extra,note("会话、独立诊断样本和插件记录分别统计，不能按时间直接归并。未读取原始对话。"));
}


// The example is the original four diagrams, isolated from the data tables.
const demoRoot=$("demo").shadowRoot;
function demoMenu(sub){
  for(const [id,label] of [["components","目录分工"],["steps","从登记到执行"],["routing","检索路径"],["diagnostics","诊断队列"]]){
    const section=demoRoot.getElementById(id);
    sub.append(button(label,"",()=>{section.scrollIntoView({block:"start"});section.tabIndex=-1;section.focus({preventScroll:true})}));
  }
}
const steps=[...demoRoot.querySelectorAll('[role="tab"]')];
function chooseStep(next){
  for(const tab of steps){
    const active=next===tab;
    tab.setAttribute("aria-selected",String(active));tab.tabIndex=active?0:-1;
    demoRoot.getElementById(tab.getAttribute("aria-controls")).hidden=!active;
  }
}
steps.forEach((tab,i)=>{
  tab.onclick=()=>chooseStep(tab);
  tab.onkeydown=e=>{
    const n=steps.length;
    const pos=({ArrowRight:(i+1)%n,ArrowLeft:(i+n-1)%n,Home:0,End:n-1})[e.key];
    if(Number.isInteger(pos)){
      e.preventDefault();chooseStep(steps[pos]);steps[pos].focus();
    }
  };
});
const queue=demoRoot.querySelector(".diagnostic"), controls=queue.querySelectorAll("[data-mode]");
for(const b of controls)b.onclick=()=>{
  const full=b.dataset.mode==="full";
  queue.classList.toggle("saturated",full);
  for(const option of controls)option.setAttribute("aria-pressed",String(b===option));
  demoRoot.getElementById("queue-note").textContent=full?"已满 64 条，丢弃新事件":"最多暂存 64 条，当前可入队";
  demoRoot.getElementById("sim-note").textContent=full
    ?"新事件没有入队。后台线程继续处理队列中的旧事件，已经返回的正常响应不受影响。"
    :"新事件进入队列，后台线程负责写出。正常响应无需等待日志写完。";
};
