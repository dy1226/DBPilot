"use strict";
const $=id=>document.getElementById(id);
const key=document.querySelector("meta[name=lab-key]").content;
const scenarios={hot:"热点库存竞争",pool:"应用连接池耗尽",lock:"MySQL 行锁等待",connections:"实例连接紧张",eviction:"Redis 内存淘汰",expiration:"缓存雪崩","redis-slow":"Redis 慢命令",offline:"Redis 不可用","slow-sql":"慢 SQL",scan:"全表扫描",breakdown:"缓存击穿",penetration:"缓存穿透"};
const profiles={daily:"日常浏览",normal:"混合业务",peak:"高峰访问",flash:"秒杀抢购",step:"阶梯加压",burst:"突发流量"};
const stages={idle:"就绪",baseline:"正常基线",injecting:"正在注入",fault:"故障期",recovery:"恢复复测",manual:"手动诊断",preparing:"准备中"};
const names={no_signal:"未发现异常",insufficient:"证据不足",pool_wait:"连接池排队",lock_wait:"行锁等待",connection_pressure:"实例连接紧张",hot_inventory:"热点库存竞争",cache_avalanche:"缓存雪崩",cache_penetration:"缓存穿透",cache_breakdown:"缓存击穿",redis_unavailable:"缓存不可达",slow_commands:"Redis 慢命令",slow_sql:"慢 SQL",full_scan:"全表扫描",eviction:"缓存淘汰"};
const states={running:"评测中",complete:"已完成",failed:"异常结束",interrupted:"已中断",stopped:"已停止"};
const fmt=v=>v==null?"—":v;
function add(p,t,txt="",cls=""){const el=document.createElement(t);el.className=cls;el.textContent=txt;p.append(el);return el}
function options(el,values){for(const [id,title] of Object.entries(values))el.add(new Option(title,id))}
options($("scenario"),scenarios);options($("range"),{all:"全部 12 个场景",...scenarios});options($("profile"),profiles);
$("profile").value="normal";
$("profile").onchange=()=>{const [u,s]={daily:[5,60],normal:[20,120],peak:[50,120],flash:[100,30],step:[100,120],burst:[100,90]}[$("profile").value];$("users").value=u;$("seconds").value=s};
const charts=[["qps","业务吞吐","req/s","#60e3bc"],["p95","响应 P95","ms","#a4afff"],["active","应用池活跃","连接","#67bcff"],["waiters","等待连接","请求","#ffb570"],["locks","MySQL 锁等待","条","#ff948e"],["hit","缓存命中率","%","#7edccf"]];
const plots=charts.map(([id,label,unit,color])=>{
 const card=add($("charts"),"div","","chart"),row=add(card,"div",label,"flex");
 const value=add(row,"b"),canvas=add(card,"canvas");
 canvas.setAttribute("aria-label",label+"最近 90 秒");canvas.setAttribute("role","img");
 return {id,value,canvas,color,unit};
});
let state=null,report=null,selected="",point=null,bench=false,errorCount=0,closed=false,latest="",lastReports="",busy=false;
function draw(){
 const data=state?.samples||[];if(!data.length||bench)return;
 const j=point==null?data.length-1:Math.max(0,Math.min(data.length-1,data.length-90+Math.round(point*89)));
 $("period").textContent=(point==null?"最近 90 秒　":"查看采样　")+new Date(data[j].at*1000).toLocaleTimeString("zh-CN",{hour12:false});
 for(const {id,value,canvas,color,unit} of plots){
  const dpr=window.devicePixelRatio||1,w=canvas.clientWidth,h=canvas.clientHeight;
  if(!w)continue;
  canvas.width=w*dpr;canvas.height=h*dpr;
  const c=canvas.getContext("2d");c.scale(dpr,dpr);
  value.style.color=color;value.textContent=fmt(data[j][id])+" "+unit;
  let top=id==="hit"?100:id==="active"?data.at(-1).limit:Math.max(1,...data.map(d=>d[id]||0));
  const x=i=>32+((i+90-data.length)/89)*(w-38),y=v=>8+(h-27)*(1-v/top);
  c.font="10px Consolas, monospace";c.fillStyle="#869dac";c.strokeStyle="#243541";
  for(const v of [0,top/2,top]){c.beginPath();c.moveTo(30,y(v));c.lineTo(w,y(v));c.stroke();c.fillText(String(+v.toFixed(1)),1,y(v)+3)}
  c.fillText("−90s",30,h-3);c.fillText("−45s",w/2,h-3);c.fillText("0s",w-16,h-3);
  c.fillStyle="#ffb57019";
  data.forEach((d,i)=>{if(d.phase==="fault")c.fillRect(x(i)-1,4,(w-38)/89+1,h-19)});
  c.strokeStyle=color;c.lineWidth=1.8;c.lineJoin="round";c.beginPath();let open=false;
  data.forEach((d,i)=>{const v=d[id];if(v==null){open=false;return}if(open)c.lineTo(x(i),y(v));else c.moveTo(x(i),y(v));open=true});c.stroke();
  if(point!=null){c.lineWidth=1;c.strokeStyle="#78909c";c.beginPath();c.moveTo(x(j),3);c.lineTo(x(j),h-16);c.stroke()}
  if(data[j][id]!=null){c.fillStyle=color;c.beginPath();c.arc(x(j),y(data[j][id]),3,0,Math.PI*2);c.fill()}
 }
}
for(const {canvas} of plots){
 canvas.onpointermove=e=>{point=(e.offsetX-32)/(canvas.clientWidth-38);draw()};
 canvas.onpointerleave=()=>{point=null;draw()};
}
window.addEventListener("resize",draw);
function showReports(el,items){
 el.replaceChildren();
 const cards=Object.entries(items).filter(([,r])=>r);
 if(!cards.length){add(el,"p","启动实验后将自动对比三个阶段。也可以在有业务流量时点击「立即诊断」。","empty");return}
 if(items.fault&&items.baseline){
  const points=[items.baseline,items.fault,items.recovery].map(r=>Object.assign({},...(r?.observations||[]).filter(o=>o.status==="ok").map(o=>o.values)));
  const fields={requests_avg_ms:"平均响应 ms",connected:"实例连接",waiters:"连接池排队",wait_edges:"锁等待",same_product:"同商品并发",slow_queries:"慢查询",select_scan:"全表扫描",evicted_delta:"缓存淘汰",expired_delta:"缓存过期",misses:"商品回源",overlap:"同键并发回源",not_found:"回源未找到",cache_errors:"缓存错误",entries:"新增慢日志"};
  const compare=add(el,"div","","compare");
  add(compare,"small","基线　→　故障期　→　恢复复测");
  for(const [k,title] of Object.entries(fields)){
   const values=points.map(p=>p[k]);
   if(!values[1]&&k!=="requests_avg_ms")continue;
   const item=add(compare,"div",title);
   const nums=add(item,"b");add(nums,"span",fmt(values[0]));add(nums,"em",fmt(values[1]));add(nums,"span",fmt(values[2]));
  }
 }
 const box=add(el,"div","","reports");
 for(const [stage,d] of cards){
  const card=add(box,"section","","report "+stage);
  add(card,"h3",stages[stage]+" · "+(names[d.finding]||d.finding));
  add(card,"small",new Date(d.end).toLocaleTimeString("zh-CN")+"　"+d.ms+" ms");
  add(card,"p",d.answer.replace("【商城联合采样】","").replace(/[a-z_]+/g,w=>names[w]||w));
  const details=add(card,"details");add(details,"summary","查看 "+d.observations.length+" 项探针证据");
  for(const o of d.observations){add(details,"p",o.tool+" · "+o.status);add(details,"pre",JSON.stringify(o.values,null,2))}
 }
}
function view(v){
 bench=v;$("live").setAttribute("aria-pressed",String(!v));$("bench").setAttribute("aria-pressed",String(v));
 $("monitor").hidden=v;$("evaluation").hidden=!v;$("heading").textContent=v?"诊断评测":"实时实验";draw();
}
$("live").onclick=()=>view(false);$("bench").onclick=()=>view(true);
function error(msg){$("error").hidden=!msg;$("error").textContent=msg}
async function api(path,opts){
 const response=await fetch(path,opts);
 if(!response.ok){const body=await response.json().catch(()=>({}));throw Error(typeof body.detail==="string"?body.detail:"操作失败，请检查参数或刷新页面。")}
 return response.json()
}
async function command(action,params={}){
 if(busy||closed)return;busy=true;error("");
 try{
  await api("/command",{method:"POST",headers:{"Content-Type":"application/json","X-Lab-Key":key},body:JSON.stringify({action,...params})});
  if(action==="shutdown"){closed=true;$("health").textContent="已请求关闭";return}
  if(action==="evaluate"){selected="";latest="";$("detail").replaceChildren()}
 }catch(e){error(e.message)}
 finally{busy=false}
 await poll()
}
const val=k=>$(k).value,num=k=>$(k).valueAsNumber;
$("traffic").onsubmit=e=>{e.preventDefault();if(state.jobs.includes("traffic"))return command("stop-traffic");command("traffic",{users:num("users"),rps:num("rps"),duration:num("seconds"),profile:val("profile")})};
$("fault").onsubmit=e=>{e.preventDefault();if(state.jobs.includes("fault"))return command("recover");command("fault",{scenario:val("scenario"),duration:num("duration")})};
$("run").onsubmit=e=>{e.preventDefault();command("evaluate",{scenario:val("range"),rounds:num("rounds"),duration:num("span")})};
$("inspect").onclick=()=>command("diagnose");$("stop").onclick=()=>command("stop");
$("shutdown").onclick=()=>{if(confirm("停止任务并关闭临时实验室？历史评测报告将保留。"))command("shutdown")};
function renderRun(r){
 report=r;const scores=$("scores"),records=$("records");scores.replaceChildren();records.replaceChildren();
 $("json").hidden=$("csv").hidden=!r;
 if(!r){add(records,"p","还没有评测报告。选择场景并开始评测。","empty");return}
 $("json").href="/reports/"+r.id;$("json").download=r.id+".json";$("csv").href="/reports/"+r.id+"?format=csv";
 const m=r.summary;
 const metrics=[["完整通过",m.passed+" / "+m.completed],["故障复现率",m.reproduction],["有效样本匹配率",m.accuracy],["恢复复测通过率",m.recovery],["基线误报率",m.false_positive],["探针和手册覆盖率",m.tools],["报告存储一致率",m.consistency],["变更请求拦截率",m.blocked]];
 for(const [k,v] of metrics){const box=add(scores,"div");add(box,"small",k);add(box,"b",v==null?"—":typeof v==="number"?v+"%":v)}
 add(records,"p",states[r.status]+"　·　"+new Date(r.started_at).toLocaleString("zh-CN")+"　·　"+(scenarios[r.scenario]||"全部场景")+" × "+r.rounds+" 轮　·　已注入 "+m.injected+" 次，有效 "+m.valid+" 次，拦截测试 "+m.safety_count+" 次。匹配率只统计基线正常且故障已复现的样本。");
 const table=add(records,"table"),head=add(add(table,"thead"),"tr"),body=add(table,"tbody");
 ["轮次","场景","基线","期望判断","实际判断","恢复","耗时","结果",""].forEach(t=>add(head,"th",t));
 const title=f=>names[f]||f||"—";
 for(const row of r.rows){
  const tr=add(body,"tr");
  for(const v of [row.round,scenarios[row.scenario],title(row.baseline?.finding),title(row.expected),title(row.actual),title(row.recovery?.finding),row.ms?row.ms+" ms":"—"])add(tr,"td",v);
  add(tr,"td",row.passed?"通过":row.error||(!row.reproduced?"未复现":"未通过"),row.passed?"ok":"bad");
  const btn=add(add(tr,"td"),"button","查看证据");
  btn.onclick=()=>{showReports($("detail"),{baseline:row.baseline,fault:row.during,recovery:row.recovery});$("detail").scrollIntoView({behavior:"smooth"})}
 }
}
$("history").onchange=()=>{selected=val("history");latest="";$("detail").replaceChildren();poll()};
async function update(s){
 state=s;const jobs=new Set(s.jobs),ev=s.evaluation,testing=jobs.has("evaluate"),load=jobs.has("traffic"),fault=jobs.has("fault");
 $("health").textContent="● 实验室在线";
 $("phase").textContent=(testing?"评测 · ":"")+(testing||fault?(scenarios[s.scenario]||"")+" · "+stages[s.phase]+(s.fault_left?" "+s.fault_left+"s":""):load?"业务运行中":jobs.has("diagnose")?"采样中":"待命");
 $("trafficTime").textContent=load?profiles[s.profile]+" "+s.traffic_left+"s":"";
 $("startLoad").textContent=load?"停止流量":"▷　启动流量";
 $("inject").textContent=fault?"提前恢复":"启动故障实验";
 $("startLoad").disabled=testing;$("inject").disabled=testing||(!fault&&jobs.has("diagnose"))||s.phase==="recovery";
 $("inspect").disabled=testing||jobs.has("diagnose");$("stop").disabled=!jobs.size;$("evaluate").disabled=!!jobs.size;
 for(const id of ["profile","users","rps","seconds"])$(id).disabled=load||testing;
 for(const id of ["scenario","duration"])$(id).disabled=fault||testing;
 $("loadResult").textContent=s.load&&!load?"上次共 "+s.load.requests+" 次请求，成功率 "+s.load.success_pct+"%":"";
 if(s.errors.length && s.errors.at(-1)!==errorCount){errorCount=s.errors.at(-1);error("上一次任务异常　"+errorCount)}
 const tail=s.samples.at(-1),connect=$("connect");connect.replaceChildren();
 if(tail){
  add(connect,"span","MySQL "+(tail.connected==null?"不可达":tail.connected+" / "+tail.capacity),tail.connected==null?"off":"");
  add(connect,"span","Redis "+(tail.redis_mb==null?"不可达":tail.redis_mb+" MB"),tail.redis_mb==null?"off":"");
  add(connect,"span","连接池 "+tail.active+" / "+tail.limit);
  add(connect,"span","请求成功率 "+(tail.success==null?"—":tail.success+"%"));
 }
 draw();
 const stamp=JSON.stringify(s.reports);if(stamp!==lastReports){lastReports=stamp;showReports($("findings"),s.reports)}
 $("progress").replaceChildren();
 if(ev){add($("progress"),"p",states[ev.status]+" · "+ev.summary.completed+" / "+ev.total+(testing?"　"+(scenarios[s.scenario]||"")+" "+stages[s.phase]:""));const bar=add($("progress"),"progress");bar.max=ev.total;bar.value=ev.summary.completed}
 const ids=[...new Set([ev?.id,...s.archive].filter(Boolean))];
 if(!ids.includes(selected))selected=ids[0]||"";
 const menu=$("history");
 if(menu.dataset.ids!==ids.join()){menu.dataset.ids=ids.join();menu.replaceChildren();for(const id of ids)menu.add(new Option((id===ev?.id?"本次评测":"历史报告")+" · "+id.slice(0,8),id))}
 menu.value=selected;
 const version=selected+(ev?.id===selected?ev.status+ev.summary.completed:"");
 if(!report||version!==latest){
   if(selected&&s.archive.includes(selected)){const r=await api("/reports/"+selected);if(r.id===selected){latest=version;renderRun(r)}}
   else renderRun(null);
 }
}
let timer,polling=false;
async function poll(){
 if(polling||closed)return;
 clearTimeout(timer);polling=true;
 try{await update(await api("/state"))}
 catch(e){$("health").textContent="连接中断";$("phase").textContent="正在重连"}
 finally{polling=false;timer=setTimeout(poll,1000)}
}
poll();
