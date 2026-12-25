"use strict";
const $ = s => document.querySelector(s);
const api = "/api/v1";
const mysql = "订单服务频繁出现数据库连接超时，但 MySQL CPU 使用率很低，帮我分析原因。";
const redis = "Redis 缓存命中率下降，为什么？";
const cases = [
  ["A","MySQL","服务连接超时",mysql],["B","MySQL","借用连接排队",mysql],
  ["C","MySQL","采样窗口缺失",mysql],["D","Redis","缓存命中率下降",redis]
];
const targets = [["orders-lab","MySQL","订单服务",mysql],["cache-lab","Redis","缓存服务",redis]];
const steps = ["route_dbpilot","retrieve_sop","collect_observations","evaluate_evidence"];
const findings = {instance_limit:"实例连接达到上限",pool_wait:"应用连接池等待",eviction:"缓存淘汰可能影响命中率",insufficient:"证据不足",both_saturated:"实例与连接池均饱和",lock_wait:"发现锁等待",slow_commands:"发现慢命令",expiration:"缓存自然过期",no_signal:"未观察到异常信号",metric:"指标查询"};
const labels = {connected:"当前连接数",limit:"容量上限",active:"活跃连接",waiters:"等待人数",rejected_delta:"拒绝增量",evicted_delta:"淘汰增量",expired_delta:"过期增量",entries:"日志条数",max_us:"最长耗时 μs",wait_edges:"等待关系",blockers:"阻塞事务"};
let live=false, selected, busy=false;
function add(parent,tag,text,cls="") {
  const el=document.createElement(tag);
  el.textContent=text; el.className=cls; parent.append(el); return el;
}
function reset() {
  $("#results").replaceChildren(); $("#status").textContent="";
  document.querySelectorAll(".steps span").forEach(el=>el.className="");
}
function choose(item) {
  if(busy) return;
  selected=item[0]; reset();
  $("#target").textContent=item[1]+" / "+selected;
  $("textarea").value=item[3];
  for(const btn of $("#cases").children) btn.setAttribute("aria-pressed",btn.dataset.id===selected);
}
function mode(value) {
  if(busy) return;
  live=value; $("#live").setAttribute("aria-pressed",live); $("#replay").setAttribute("aria-pressed",!live);
  $("#auth").hidden=!live;
  $("#note").textContent=live?"仅访问本机实验环境，需启用实时探针。":"四组固定观测，可对比相同症状下的不同结论。";
  $("#cases").replaceChildren();
  const items=live?targets:cases;
  for(const item of items) {
    const button=add($("#cases"),"button",""); button.dataset.id=item[0];
    add(button,"span",item[0]+"  /  "+item[1]); button.append(item[2]); button.onclick=()=>choose(item);
  }
  choose(items[0]);
}
function render(data) {
  const d=data.diagnosis;
  const box=add($("#results"),"section","","panel");
  add(box,"code",d?(d.source==="live"?"LIVE":"REPLAY "+d.replay_id)+"　/　"+d.target:data.intent||"DBPilot");
  add(box,"h2",d?findings[d.finding]:data.refused?"已拒绝请求":"助手回复");
  if(data.answer) add(box,"p",data.answer);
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
  $("#run").value="";
  const res=await fetch(api+"/chat/stream",{method:"POST",headers:headers(),body:JSON.stringify(body)});
  if(!res.ok) throw Error(res.status===401?"请检查实验令牌和实时采样开关。":"请求失败 · HTTP "+res.status);
  const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer="",answered=false;
  try {
    while(true) {
      const {done,value}=await reader.read();
      if(done) break;
      const lines=(buffer+value).split("\n"); buffer=lines.pop();
      for(const line of lines) {
        if(!line.startsWith("data:")) continue;
        const event=JSON.parse(line.slice(5));
        if(event.run_id) $("#run").value=event.run_id;
        const i=steps.indexOf(event.node);
        if(i>=0) document.querySelectorAll(".steps span")[i].className="done";
        if(event.event==="answer") { render(event.data); answered=true; }
      }
    }
  } catch(e) { if(!answered && !$("#run").value) throw e; }
  if(!answered) {
    if(live && $("#run").value) await report();
    else throw Error("连接已断开，请重新分析。");
  }
}
async function submit(handler) {
  if(busy) return;
  reset(); busy=true;
  document.querySelectorAll("button,input,textarea").forEach(el=>el.disabled=true);
  $("#status").textContent="正在读取证据…";
  try { await handler(); $("#status").textContent=""; }
  catch(e) { $("#status").textContent=e.message; }
  finally { busy=false; document.querySelectorAll("button,input,textarea").forEach(el=>el.disabled=false); }
}
$("#replay").onclick=()=>mode(false);
$("#live").onclick=()=>mode(true);
$("#fetch").onclick=()=>submit(report);
$("form").onsubmit=e=>{e.preventDefault();submit(stream);};
mode(false);
