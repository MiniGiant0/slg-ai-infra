#!/usr/bin/env python3
"""对策展示页生成：读个人和所有项目的对策文件，再读纠错台账反查来源错误项，生成展示页（数据内嵌，不需起服务）。

规则源：docs/设计/规则方案页/错误闭环方案.html 第三节「对策库」。
输出：私有仓 personal/docs/设计/对策库/对策库.html（生成物，勿手改；measures.py 每次写入后自动重出）。
复发次数：关联到该对策、结论为「成立」的错误项，按条目去重后的条数减 1；「新要求」「不成立」不计。
用法：measures_view.py [--out 路径]
"""
import argparse, json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record import PRIVATE  # noqa: E402
import record, measures, view  # noqa: E402

OUT = PRIVATE / "personal/docs/设计/对策库/对策库.html"
STYLE = re.search(r"<style>.*?</style>", view.PAGE, re.S).group(0)
FOUND = ("成立·需对策", "成立·一次性")

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>对策库</title>
<!-- 生成物：由 global/engine/errors/measures_view.py 读对策文件与纠错台账生成，勿手改 -->
__STYLE__
<style>
.row{grid-template-columns:70px 1fr 120px 76px 70px}
.rec{color:var(--sub);font-size:12px;text-align:right;white-space:nowrap}
.s-待定机制{--c:var(--todo)}.s-执行中{--c:var(--doing)}.s-已落地{--c:var(--done)}.s-退役{--c:var(--todo)}
.mech{color:var(--sub);font-size:12px}
.bar label{color:var(--sub);font-size:13px;margin-right:4px}
.bar .tip{background:var(--panel);color:var(--sub);border:1px solid var(--line);border-radius:50%;width:20px;height:20px;padding:0;font:600 12px/18px var(--mono);cursor:pointer;margin:0 12px 0 -6px;vertical-align:middle}
.bar .tip:hover{color:var(--acc);border-color:var(--acc)}
.bar select{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:6px;font:inherit;font-size:13px;padding:2px 8px;margin-right:12px}
@media (max-width:700px){.row{grid-template-columns:1fr auto}.row .mech,.row .rec{display:none}}
</style>
</head>
<body>
<main>
<article data-export><h1>对策库</h1></article>
<div class="kpis" id="kpis"></div>
<div class="bar" id="filter"><label>状态</label><select id="fs"></select><label>机制</label><select id="fm"></select><button class="tip" title="机制说明" aria-label="机制说明" onclick="location.hash='机制说明'">!</button></div>
<div id="groups"></div>
</main>
<div id="mask"></div>
<aside id="detail" aria-modal="true" role="dialog"></aside>
<script type="application/json" id="data">__DATA__</script>
<script>
var DATA=JSON.parse(document.getElementById('data').textContent),M=DATA.measures,LAYERS=DATA.layers;
var STS=['待定机制','执行中','已落地','退役'],MECHS=['待定','闸门','固定格式+闸门','行为题','检查清单'];
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function st(s){return '<span class="st s-'+esc(s)+'">'+esc(s)+'</span>'}
function opts(el,arr){el.innerHTML=['全部'].concat(arr).map(function(x){return '<option>'+x+'</option>'}).join('');el.onchange=render}
opts(document.getElementById('fs'),STS);opts(document.getElementById('fm'),MECHS);
function kpis(){
  var live=M.filter(function(m){return m.status!=='退役'});
  var gate=live.filter(function(m){return m.status==='已落地'&&(m.mechanism==='闸门'||m.mechanism==='固定格式+闸门')}).length;
  var top=live.slice().sort(function(a,b){return b.recur-a.recur})[0];
  var k=[['对策总数',live.length],['闸门占比',live.length?Math.round(gate*100/live.length)+'%':'—'],['已落地',live.filter(function(m){return m.status==='已落地'}).length],['复发最多',top&&top.recur?top.id+'（'+top.recur+'）':'—']];
  document.getElementById('kpis').innerHTML=k.map(function(x){return '<div class="kpi"><b>'+x[1]+'</b><span>'+x[0]+'</span></div>'}).join('');
}
function render(){
  kpis();
  var fs=document.getElementById('fs').value,fm=document.getElementById('fm').value,h='';
  LAYERS.forEach(function(L){
    var ms=M.filter(function(m){return m.layer===L&&(fs==='全部'||m.status===fs)&&(fm==='全部'||m.mechanism===fm)});
    h+='<section class="group"><h2>'+esc(L==='个人'?'个人':'项目 '+L.slice(3))+'<small>'+ms.length+' 条</small></h2>';
    h+=ms.length?ms.map(function(m){return '<div class="row" data-id="'+esc(m.id)+'"><span class="id">'+esc(m.id)+'</span><span class="sum">'+esc(m.desc)+'</span><span class="mech">'+esc(m.mechanism)+'</span>'+st(m.status)+'<span class="rec">复发 '+m.recur+'</span></div>'}).join(''):'<div class="empty">暂无</div>';
    h+='</section>';
  });
  var g=document.getElementById('groups');g.innerHTML=h;
  g.querySelectorAll('.row').forEach(function(r){r.onclick=function(){location.hash=r.dataset.id}});
}
function detail(m){
  var a=m.artifacts||{},h='<button class="close" onclick="location.hash=\'\'">关闭</button><div class="id">'+esc(m.id)+'　'+esc(m.layer)+'</div><h2>'+esc(m.desc)+'</h2>';
  h+='<table>'+[['状态',m.status],['机制',m.mechanism],['关联规则',(m.rules||[]).join('、')],['场景',(m.scenes||[]).join('、')],['重要性',m.importance],['最后确认',m.confirmed_at],
    ['闸门',(a.gates||[]).join('、')],['题',(a.questions||[]).join('、')],['检查清单',(a.checklists||[]).join('、')],['来源任务',m.task],['复发次数',String(m.recur)],
    ['退役原因',m.retired_note],['被取代',m.replaced_by]].filter(function(r){return r[1]}).map(function(r){return '<tr><td>'+r[0]+'</td><td>'+esc(r[1])+'</td></tr>'}).join('')+'</table>';
  h+='<h3>来源错误项</h3>';
  if(!m.sources.length)h+='<div class="empty">暂无</div>';
  m.sources.forEach(function(s){h+='<div class="who-tag">'+esc(s.eid)+' 第 '+s.no+' 项　'+esc(s.verdict||'')+'　'+esc(s.desc||'')+'</div><div class="quote">'+esc(s.note||'（无原话）')+'</div><div style="height:10px"></div>'});
  return h;
}
var MECH_HELP='<button class="close" onclick="location.hash=\'\'">关闭</button><h2>机制的分类和关系</h2>'+
  '<p class="sub">定机制有固定顺序：从①往下选，能用前面的就不用后面的，最后一定落在其中一种。依据：错误闭环方案第三节第 4 步「定机制」。</p>'+
  '<table><tr><td>顺序</td><td>机制</td><td>什么时候用</td><td>能不能当场拦</td></tr>'+
  [['①','闸门','脚本能直接判对错','能，出手时就拦'],['②','固定格式+闸门','先把输出改成固定格式，脚本才能判','能'],['③','行为题','改了格式脚本也判不了','不能，只能事后测'],['④','检查清单','人犯的错，机器拦不了','不能，交给你自查']]
  .map(function(r){return '<tr>'+r.map(function(c){return '<td>'+c+'</td>'}).join('')+'</tr>'}).join('')+'</table>'+
  '<h3>其他取值</h3><p class="sub">待定：对策已建、机制还没选，状态为「待定机制」。</p>'+
  '<h3>和闸门占比的关系</h3><p class="sub">闸门占比只计「已落地」且机制为①闸门或②固定格式+闸门的对策；③④不能当场拦，不计入。</p>';
function route(){
  var id=decodeURIComponent(location.hash.slice(1)),m=M.find(function(x){return x.id===id});
  var d=document.getElementById('detail'),k=document.getElementById('mask');
  if(id==='机制说明'){d.innerHTML=MECH_HELP;d.scrollTop=0;d.classList.add('open');k.classList.add('open')}else if(m){d.innerHTML=detail(m);d.scrollTop=0;d.classList.add('open');k.classList.add('open')}else{d.classList.remove('open');k.classList.remove('open')}
}
document.getElementById('mask').onclick=function(){location.hash=''};
document.addEventListener('keydown',function(e){if(e.key==='Escape')location.hash=''});
window.addEventListener('hashchange',route);
render();route();
</script>
</body>
</html>
"""


def build():
    srcs = {}
    for _, _, e in record.load_all():
        for it in record.live_items(e):
            c = it.get("countermeasure")
            if c and c.startswith("C-"):
                srcs.setdefault(c, []).append({"eid": e["id"], "no": it["no"], "desc": it.get("desc"),
                                               "verdict": it.get("verdict"), "note": e.get("note")})
    ms = []
    for _, _, m in measures.load_all():
        s = srcs.get(m["id"], [])
        found = {x["eid"] for x in s if x["verdict"] in FOUND}
        ms.append(dict(m, sources=s, recur=max(0, len(found) - 1)))
    return {"measures": ms, "layers": [layer for _, layer in measures.files()]}


def render(out=None):
    out = Path(out) if out else OUT
    js = json.dumps(build(), ensure_ascii=False).replace("</", "<\\/")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(PAGE.replace("__STYLE__", STYLE).replace("__DATA__", js), encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out")
    print(f"已生成 {render(ap.parse_args().out)}")
