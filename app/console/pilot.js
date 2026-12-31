"use strict";
const $ = s => document.querySelector(s);
const api = "/api/v1";
const mysql = "订单服务频繁出现数据库连接超时，但 MySQL CPU 使用率很低，帮我分析原因。";
const redis = "Redis 缓存命中率下降，为什么？";
const cases = [
  ["A","MySQL","服务连接超时",mysql],["B","MySQL","借用连接排队",mysql],
  ["C","MySQL","采样窗口缺失",mysql],["D","Redis","缓存命中率下降",redis]
];
const extraCases=[
  ["E","MySQL","从连接查到锁等待","MySQL 连接超时，先排查连接池，再看其他原因。"],
  ["F","Redis","从命中率查到慢日志","Redis 命中率下降且变慢，请先排查淘汰再分析延迟。"]
];
const guides={mysql_connections:"实例连接与应用连接池",mysql_locks:"锁等待",redis_memory:"淘汰与过期",redis_latency:"慢日志"};
const decisions={rules:"本地规则",model:"模型选择",fallback:"规则回退"};
const stops={timeout:"时间预算已用完",round_limit:"达到轮数上限",tool_limit:"达到工具预算",model_stop:"模型结束检查",no_sop:"缺少手册",evidence:"已观察到相关信号",exhausted:"已完成可用检查"};
const targets = [["orders-lab","MySQL","订单服务",mysql],["cache-lab","Redis","缓存服务",redis]];
const steps = ["route_dbpilot","retrieve_sop","collect_observations","evaluate_evidence"];
const findings = {instance_limit:"实例连接达到上限",pool_wait:"应用连接池等待",eviction:"缓存淘汰可能影响命中率",insufficient:"证据不足",both_saturated:"实例与连接池均饱和",lock_wait:"发现锁等待",slow_commands:"发现慢命令",expiration:"缓存自然过期",no_signal:"未观察到异常信号",metric:"指标查询"};
const labels = {connected:"当前连接数",limit:"容量上限",active:"活跃连接",waiters:"等待人数",rejected_delta:"拒绝增量",evicted_delta:"淘汰增量",expired_delta:"过期增量",entries:"日志条数",max_us:"最长耗时 μs",wait_edges:"等待关系",blockers:"阻塞事务"};
guides.shoplab="商城跨组件联合诊断";
Object.assign(findings,{hot_inventory:"热点库存竞争",slow_sql:"慢查询伴随大量顺序读",full_scan:"高频全表扫描",cache_avalanche:"疑似缓存雪崩",cache_breakdown:"疑似缓存击穿",cache_penetration:"疑似缓存穿透",connection_pressure:"实例连接紧张",redis_unavailable:"缓存访问异常"});
Object.assign(labels,{requests:"请求数",errors:"错误数",requests_avg_ms:"平均响应 ms",checkout_avg_ms:"下单平均耗时 ms",same_product:"同一商品并发更新数",misses:"商品回源",cache_errors:"缓存错误",overlap:"同键并发回源",slow_queries:"慢查询数",select_scan:"全表扫描",questions:"语句次数",handler_read_rnd_next:"顺序读次数",commands:"Redis 命令数"});
let live=false, selected, busy=false;
function add(parent,tag,text,cls="") {
  const el=document.createElement(tag);
  el.textContent=text; el.className=cls; parent.append(el); return el;
}
let sessionId=null, lastQuestion="", turn=0;
function newChat(){
  sessionId=null; lastQuestion=""; turn=0;
  $("#run").value="";
  $("#previous").replaceChildren();
  $("#turn").textContent="02　/　诊断请求";
  $("#go").textContent="开始分析　↗";
  $("#prompts").hidden=true;
  $("textarea").value="";
  $("textarea").placeholder="描述故障或查询指标";
  reset();
}
function archive(){
  if(!lastQuestion || !$("#results").firstElementChild) return;
  const row=document.createElement("details");
  add(row,"summary","第 "+turn+" 轮　"+lastQuestion);
  row.append(...$("#results").children);
  $("#previous").prepend(row);
  if($("#previous").childElementCount>8) $("#previous").lastElementChild.remove();
  lastQuestion="";
}
function reset() {
  $("#results").replaceChildren(); $("#status").textContent="";
  document.querySelectorAll(".steps span").forEach(el=>el.className="");
}
function choose(item) {
  if(busy) return;
  selected=item[0]; newChat();
  $("#target").textContent=item[1]+" / "+selected;
  $("textarea").value=item[3];
  for(const btn of $("#cases").children) btn.setAttribute("aria-pressed",btn.dataset.id===selected);
}
let capabilities;
function notifyModel(){
  const enabled=capabilities?.llm && capabilities.llm!=="offline" && (!live || capabilities.llm_live);
  $("#model").textContent=enabled ? capabilities.llm+" · 问题和诊断证据可能发送到模型服务，请勿输入敏感信息。" : capabilities?.degraded ? "模型密钥未配置，使用本地规则。" : "本地规则模式";
}
function addCase(item){
  const button=add($("#cases"),"button",""); button.dataset.id=item[0];button.disabled=busy;
  button.setAttribute("aria-pressed",item[0]===selected);
  add(button,"span",item[0]+"  /  "+item[1]); button.append(item[2]); button.onclick=()=>choose(item);
}
function mode(value) {
  if(busy) return;
  live=value; $("#live").setAttribute("aria-pressed",live); $("#replay").setAttribute("aria-pressed",!live);
  $("#auth").hidden=!live;
  $("#note").textContent=live?"仅访问本机实验环境，需启用实时探针。":"四组固定观测，可对比相同症状下的不同结论。";
  $("#cases").replaceChildren();
  const items=live?(capabilities?.shoplab?[["orders-lab","商城联合诊断","下单慢 · MySQL + Redis + 应用","为什么现在下单这么慢？"],targets[1]]:targets):capabilities?.agent?[...cases,...extraCases]:cases;
  if(live && capabilities?.shoplab) $("#note").textContent="商城联合采样已启用。可在同一会话追问“现在恢复了吗？”";
  if(!live && capabilities?.agent) $("#note").textContent="已启用多步诊断。选择 E 或 F 查看逐轮检查记录。";
  for(const item of items) addCase(item);
  choose(items[0]);
  if(capabilities) notifyModel();
}
function render(data) {
  const d=data.diagnosis;
  const box=add($("#results"),"section","","panel");
  add(box,"code",d?(d.source==="live"?"LIVE":"REPLAY "+d.replay_id)+"　/　"+d.target:data.intent||"DBPilot");
  add(box,"h2",d?findings[d.finding]:data.refused?"已拒绝请求":"助手回复");
  const m=data.memory;
  if(m && m.action!=="disabled"){
    if(m.referenced_turn) add(box,"code",m.action==="refresh"?"重新检查第 "+m.referenced_turn+" 轮的任务":"引用第 "+m.referenced_turn+" 轮 · "+(m.observed_at||""));
    if(m.scope_changed) add(box,"p","诊断范围已切换，旧上下文已清除。","warn");
    if(!m.saved) add(box,"p","会话已被另一个请求更新，本轮未写入记忆。","warn");
  }
  if(data.answer) add(box,"p",data.answer).style.whiteSpace="pre-wrap";
  const ai=data.llm,u=data.token_usage;
  if(ai && (ai.calls || ai.fallbacks.length)) {
    const counts=ai.usage_complete ? u.total_tokens : u.total_tokens+"（统计不完整）";
    const source={llm:"模型",rules:"规则",local:"本地",partial:"部分解读"};
    add(box,"code",[ai.model,"路由 "+source[ai.route],"回答 "+source[ai.report],
      ai.calls+" 次调用","输入 "+u.prompt_tokens,"输出 "+u.completion_tokens,"合计 "+counts+" tokens"].filter(Boolean).join(" · "));
    if(ai.fallbacks.length) add(box,"p","已保留本地结果 · "+ai.fallbacks.join(" / "),"warn");
  }
  if(d?.agent) {
    const trace=d.agent;
    add(box,"h3","检查过程 · "+trace.steps.length+" 轮 / "+trace.tool_calls+" 次探针调用");
    for(const [i,s] of trace.steps.entries()){
      const row=add(box,"details","");
      add(row,"summary",(i+1)+"　"+guides[s.guide]+" · "+decisions[s.selected_by]+" → "+findings[s.finding]);
      add(row,"p",s.summary);
      add(row,"code",s.tools.join(" / ")+" · "+(s.start||"?")+" → "+s.end);
    }
    add(box,"p",(stops[trace.stop]||trace.stop)+" · 模型规划 "+trace.plans+" 次");
  }
  if(d) {
    add(box,"p",(d.start||"起点未知")+"  →  "+d.end+"　UTC");
    if(d.missing.length) add(box,"p","缺少证据　"+d.missing.join("、"),"warn");
    for(const o of d.observations) {
      add(box,"h3",o.tool+"　·　"+o.status);
      if(o.sampled_at) add(box,"p",o.sampled_at);
      const grid=add(box,"div","","data");
      for(const [k,v] of Object.entries(o.values)) add(add(grid,"div",labels[k]||k),"b",String(v));
    }
    add(box,"h3","建议下一步"); add(box,"p",d.next_step);
    if(d.run_id) add(box,"code",d.run_id);
  }
  if(data.citations?.length) {
    const refs=add(box,"details","");
    add(refs,"summary","知识依据 · "+data.citations.length);
    for(const c of data.citations) {
      add(refs,"p",c.title+" / "+c.section);
      add(refs,"code",c.evidence_id+" · "+c.index_version);
    }
  }
}
function headers() {
  const h={"Content-Type":"application/json"};
  if(live) {
    if(!$("#token").value) throw Error("请先填写实验令牌。");
    h.Authorization="Bearer "+$("#token").value;
  }
  return h;
}
async function report() {
  const id=$("#run").value.trim();
  if(!/^run_[\w-]+$/.test(id)) throw Error("请输入有效的实时报告编号。");
  const res=await fetch(api+"/diagnoses/"+id,{headers:headers()});
  if(!res.ok) throw Error("报告尚未保存或无权访问，请核对令牌与编号。");
  render(await res.json());
}
async function stream() {
  const message=$("textarea").value.trim();
  if(!message) throw Error("请输入诊断问题。");
  const body=live?{message,target_id:selected}:{message,replay_id:selected};
  if(sessionId) body.session_id=sessionId;
  $("#run").value="";
  const res=await fetch(api+"/chat/stream",{method:"POST",headers:headers(),body:JSON.stringify(body)});
  if(!res.ok) throw Error(res.status===401?"请检查实验令牌和实时采样开关。":"请求失败 · HTTP "+res.status);
  const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer="",answered=false,preview,runId;
  try {
    while(true) {
      const {done,value}=await reader.read();
      if(done) break;
      const lines=(buffer+value).split("\n"); buffer=lines.pop();
      for(const line of lines) {
        if(!line.startsWith("data:")) continue;
        const event=JSON.parse(line.slice(5));
        if(event.run_id) runId=event.run_id;
        const i=steps.indexOf(event.node);
        if(i>=0) document.querySelectorAll(".steps span")[i].className="done";
        if(event.guide) $("#status").textContent="第 "+event.round+" 轮 · "+decisions[event.selected_by]+" · 正在检查"+guides[event.guide];
        if(event.check){
          $("#status").textContent=guides[event.check.guide]+" · "+findings[event.check.finding];
          document.querySelectorAll(".steps span").forEach(el=>el.className="done");
        }
        if(event.event==="token") {
          if(!preview) {
            preview=add($("#results"),"p","","panel");
            preview.style.whiteSpace="pre-wrap";
          }
          preview.textContent+=event.text;
          $("#status").textContent="正在整理回答…";
        }
        if(event.event==="answer") {
          preview?.remove();
          const data=event.data;
          render(data); answered=true;
          if(data.diagnosis?.run_id) $("#run").value=data.diagnosis.run_id;
          if(data.memory && data.memory.action!=="disabled"){
            sessionId=data.session_id; turn=data.memory.turn;
            lastQuestion=live?"实时诊断":message;
            $("#turn").textContent="02　/　当前对话 · 第 "+turn+" 轮";
            $("#go").textContent="发送　↗";
            $("textarea").value="";
            $("textarea").placeholder="继续追问，或输入新的诊断问题";
            $("#prompts").hidden=!(data.diagnosis || data.memory.referenced_turn);
          }
        }
      }
    }
  } catch(e) { if(!answered && !runId) throw e; }
  if(!answered) {
    if(live && runId) { $("#run").value=runId; preview?.remove(); await report(); }
    else throw Error("连接已断开，请重新分析。");
  }
}
async function submit(handler) {
  if(busy) return;
  if(handler===stream && !$("textarea").value.trim()){$("#status").textContent="请输入诊断问题。"; return;}
  archive(); reset(); busy=true;
  document.querySelectorAll("button,input,textarea").forEach(el=>el.disabled=true);
  $("#status").textContent="正在读取证据…";
  try { await handler(); $("#status").textContent=""; }
  catch(e) { $("#status").textContent=e.message; }
  finally { busy=false; document.querySelectorAll("button,input,textarea").forEach(el=>el.disabled=false); }
}
$("#newchat").onclick=()=>{newChat();$("textarea").focus();};
for(const button of $("#prompts").children) button.onclick=()=>{
  $("textarea").value=button.textContent;
  $("textarea").focus();
};
$("#replay").onclick=()=>mode(false);
$("#live").onclick=()=>mode(true);
$("#fetch").onclick=()=>submit(report);
$("form").onsubmit=e=>{e.preventDefault();submit(stream);};
mode(false);
fetch(api+"/capabilities").then(r=>r.json()).then(data=>{
    capabilities=data;notifyModel();
    if(data.agent && !live) {
      $("#note").textContent="已启用多步诊断。选择 E 或 F 查看逐轮检查记录。";
      for(const item of extraCases) addCase(item);
    }
  })
  .catch(()=>{$("#model").textContent="模型状态未知，请勿输入敏感信息。";});
