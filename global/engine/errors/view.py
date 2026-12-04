#!/usr/bin/env python3
"""纠错台账展示页生成：读台账 jsonl，生成可直接用浏览器打开的展示页（数据内嵌，不需起服务）。

规则源：docs/设计/规则方案页/错误闭环方案.html 第二节「收集·展示」。
输出：私有仓 personal/docs/设计/错误闭环方案/错误收集.html、错误处理.html（生成物，勿手改；record.py 每次写入后自动重出）。
用法：view.py [--out 路径]
"""
import argparse, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record import PRIVATE, SOURCES, load_all  # noqa: E402

DIR = PRIVATE / "personal/docs/设计/错误闭环方案"
OUT = DIR / "错误收集.html"
PAGES = {"收集": "错误收集.html", "处理": "错误处理.html"}

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<!-- 生成物：由 global/engine/errors/view.py 读纠错台账生成，勿手改 -->
<style>
:root{--bg:#16151a;--panel:#1e1d23;--panel2:#26252c;--line:#36343c;--fg:#ece8e1;--sub:#a8a39a;--acc:#e8a07f;--link:#8fb8e8;
--done:#8fc9a0;--doing:#e8a07f;--next:#edc77c;--todo:#77736c;--bad:#e3787f;--mono:"SF Mono",Menlo,Consolas,monospace;color-scheme:dark}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;font-size:15px;line-height:1.7}
main{max-width:1040px;margin:0 auto;padding:28px 16px 80px}
h1{font-size:26px;margin:0 0 4px}
.sub{color:var(--sub);font-size:13px}
.kpis{display:flex;gap:10px;flex-wrap:wrap;margin:18px 0}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 16px;min-width:120px}
.kpi b{display:block;font-size:24px;line-height:1.2}
.kpi span{color:var(--sub);font-size:12px}
.bar{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0 4px}
.bar button{background:var(--panel);border:1px solid var(--line);border-radius:6px;color:var(--sub);font:inherit;font-size:13px;padding:3px 12px;cursor:pointer}
.bar button.on{color:var(--fg);border-color:var(--acc)}
.group{margin-top:26px}
.group h2{font-size:18px;margin:0 0 8px;padding-bottom:6px;border-bottom:1px solid var(--line);color:var(--acc);display:flex;gap:10px;align-items:baseline}
.group h2 small{color:var(--sub);font-size:13px;font-weight:normal}
.row{display:grid;grid-template-columns:140px 76px 1fr 120px;gap:12px;align-items:center;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--panel);margin:6px 0;cursor:pointer}
.row:hover{border-color:var(--acc)}
.id{font-family:var(--mono);font-size:13px;color:var(--sub)}
.st{font-size:12px;padding:1px 8px;border-radius:10px;border:1px solid var(--c);color:var(--c);justify-self:start;white-space:nowrap}
.src{color:var(--sub);font-size:12px;text-align:right}
.empty{color:var(--todo);padding:8px 2px}
.s-待查{--c:var(--next)}.s-待确认{--c:var(--doing)}.s-处理中{--c:var(--doing)}.s-已结{--c:var(--done)}.s-已否决{--c:var(--todo)}
@media (max-width:700px){.row{grid-template-columns:1fr auto}.row .sum{grid-column:1/-1}.src{display:none}}
/* 流程图 */
.flow{margin-top:30px;padding:16px;border:1px solid var(--line);border-radius:10px;background:var(--panel)}
.flow h2{font-size:16px;margin:0 0 12px;color:var(--acc)}
.fl{display:grid;grid-template-columns:1fr 28px 1fr 28px 1fr;align-items:center;gap:4px}
.col{display:flex;flex-direction:column;gap:8px}
.box{border:1px solid var(--line);border-radius:8px;background:var(--panel2);padding:8px 12px;font-size:13px}
.box b{display:block;font-size:14px;color:var(--fg)}
.box span{color:var(--sub)}
.box.key{border-color:var(--acc)}
.arr{color:var(--acc);text-align:center;font-size:20px}
.box code{font-family:var(--mono);font-size:12px;color:var(--sub);word-break:break-all}
@media (max-width:760px){.fl{grid-template-columns:1fr}.arr{transform:rotate(90deg)}}
.nav{display:flex;gap:8px;margin:6px 0 0}
.nav a,.nav span{font-size:13px;padding:2px 12px;border-radius:6px;border:1px solid var(--line);color:var(--sub);text-decoration:none}
.nav span{color:var(--fg);border-color:var(--acc)}
.board{display:grid;grid-template-columns:repeat(6,minmax(150px,1fr));gap:10px;margin-top:20px;overflow-x:auto}
.lane{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px;min-height:120px}
.lane h3{font-size:14px;margin:0 0 8px;color:var(--acc);display:flex;justify-content:space-between}
.lane h3 small{color:var(--sub);font-weight:normal}
.card{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px 10px;margin-bottom:8px;cursor:pointer;font-size:13px}
.card:hover{border-color:var(--acc)}
.card .cnt{color:var(--sub);font-size:11px;margin-top:4px}
@media (max-width:760px){.board{grid-template-columns:1fr}}
.s-待测{--c:var(--link)}.s-已结束{--c:var(--done)}
/* 二级页 */
#mask{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;z-index:10}
#detail{position:fixed;top:0;right:0;bottom:0;width:min(860px,100%);background:var(--bg);border-left:1px solid var(--line);overflow-y:auto;padding:22px 22px 60px;display:none;z-index:11}
#detail.open,#mask.open{display:block}
#detail h2{font-size:20px;margin:6px 0 12px}
#detail h3{font-size:15px;margin:22px 0 6px;color:var(--acc)}
.close{float:right;background:none;border:1px solid var(--line);color:var(--sub);border-radius:6px;padding:2px 10px;cursor:pointer;font:inherit}
table{border-collapse:collapse;width:100%;font-size:13px}
td{border:1px solid var(--line);padding:6px 10px;vertical-align:top}
td:first-child{color:var(--sub);white-space:nowrap;width:110px;background:var(--panel2)}
.quote{background:var(--panel);border-left:3px solid var(--acc);padding:8px 12px;white-space:pre-wrap;border-radius:4px}
.msg{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:10px 12px;white-space:pre-wrap;font-size:13px;max-height:340px;overflow:auto}
.msg.full{max-height:none}
.who-tag{font-size:12px;color:var(--sub);margin-bottom:4px}
.more{background:none;border:0;color:var(--link);cursor:pointer;font:inherit;font-size:12px;padding:2px 0}
ul{margin:4px 0;padding-left:20px}
</style>
</head>
<body>
<main>
<article data-export>
<h1>__TITLE__</h1>
</article>
<nav class="nav">__NAV__</nav>
<div class="kpis" id="kpis"></div>
<div class="bar" id="filter"></div>
<div id="groups"></div>
<template id="flow-tpl">__FLOW__</template>
</main>
<div id="mask"></div>
<aside id="detail" aria-modal="true" role="dialog"></aside>
<script type="application/json" id="data">__DATA__</script>
<script>
var ALL=JSON.parse(document.getElementById('data').textContent);
var MODE='__MODE__';
var D=ALL.filter(function(e){return MODE==='收集'?(e.status==='待确认'||e.status==='待查'):(['处理中','已结束','待测'].indexOf(e.status)>=0)});
var STEPS=['核实','归因','归到对策','定机制','执行'];
var SRC=__SRC__;
var ST=MODE==='收集'?['待确认','待查']:['处理中','待测','已结束'];
var GROUPS=[['AI 的错',function(e){return e.source!=='verify'&&e.who!=='人'}],['closeday 反馈的错',function(e){return e.source==='verify'}],['人的错',function(e){return e.source!=='verify'&&e.who==='人'}]];
var cur='全部';
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function st(s){return '<span class="st s-'+esc(s)+'">'+esc(s)+'</span>'}
function kpis(){
  var n=function(f){return D.filter(f).length};
  var h=MODE==='处理'?[['处理中',n(function(e){return e.status==='处理中'})],['待测',n(function(e){return e.status==='待测'})],['已结束',n(function(e){return e.status==='已结束'})]]:[['总数',D.length],['AI 的错',n(function(e){return e.source!=='verify'&&e.who!=='人'})],['closeday 反馈的错',n(function(e){return e.source==='verify'})],['人的错',n(function(e){return e.source!=='verify'&&e.who==='人'})],['待查',n(function(e){return e.status==='待查'})],['待确认',n(function(e){return e.status==='待确认'})]];
  document.getElementById('kpis').innerHTML=h.map(function(k){return '<div class="kpi"><b>'+k[1]+'</b><span>'+k[0]+'</span></div>'}).join('');
  var f=['全部'].concat(ST.filter(function(s){return D.some(function(e){return e.status===s})}));
  var bar=document.getElementById('filter');
  bar.innerHTML=f.map(function(s){return '<button class="'+(s===cur?'on':'')+'" data-s="'+esc(s)+'">'+esc(s)+'</button>'}).join('');
  bar.querySelectorAll('button').forEach(function(b){b.onclick=function(){cur=b.dataset.s;render()}});
}
function lane(e){
  if(e.status!=='处理中')return '已完成';
  var it=(e.items||[]).filter(function(i){return i.step!=='完成'});
  if(!it.length)return '核实';
  return STEPS[Math.min.apply(null,it.map(function(i){var k=STEPS.indexOf(i.step);return k<0?0:k}))];
}
function board(){
  var lanes=STEPS.concat(['已完成']),h='<div class="board">';
  lanes.forEach(function(l){
    var es=D.filter(function(e){return lane(e)===l});
    h+='<div class="lane"><h3>'+l+'<small>'+es.length+'</small></h3>';
    h+=es.map(function(e){
      var c={};(e.items||[]).forEach(function(i){c[i.step]=(c[i.step]||0)+1});
      var cnt=Object.keys(c).map(function(k){return k+' '+c[k]}).join('，');
      return '<div class="card" data-id="'+esc(e.id)+'"><div class="id">'+esc(e.id)+'</div>'+esc(e.summary||e.note||'（无摘要）')+'<div class="cnt">'+(l==='已完成'?st(e.status):'')+(cnt?' 项：'+esc(cnt):' 尚未拆项')+'</div></div>'}).join('')||'<div class="empty">暂无</div>';
    h+='</div>';
  });
  return h+'</div>';
}
function render(){
  kpis();
  if(MODE==='处理'){var g=document.getElementById('groups');g.innerHTML=board();g.querySelectorAll('.card').forEach(function(r){r.onclick=function(){location.hash=r.dataset.id}});return;}
  var html='';
  GROUPS.forEach(function(w){
    var es=D.filter(function(e){return w[1](e)&&(cur==='全部'||e.status===cur)}).sort(function(a,b){return a.id<b.id?1:-1});
    html+='<section class="group"><h2>'+w[0]+'<small>'+es.length+' 条</small></h2>';
    html+=es.length?es.map(function(e){return '<div class="row" data-id="'+esc(e.id)+'"><span class="id">'+esc(e.id)+'</span>'+st(e.status)+'<span class="sum">'+esc(e.summary||e.note||'（无摘要）')+'</span><span class="src">'+esc(SRC[e.source]||e.source)+'</span></div>'}).join(''):'<div class="empty">暂无</div>';
    html+='</section>';
  });
  html+=document.getElementById('flow-tpl').innerHTML;
  var g=document.getElementById('groups');g.innerHTML=html;
  g.querySelectorAll('.row').forEach(function(r){r.onclick=function(){location.hash=r.dataset.id}});
}
function msg(label,text){
  if(!text)return '';
  var id='m'+Math.random().toString(36).slice(2);
  return '<div class="who-tag">'+label+'</div><div class="msg" id="'+id+'">'+esc(text)+'</div><button class="more" onclick="document.getElementById(\''+id+'\').classList.toggle(\'full\')">展开／收起</button>';
}
function detail(e){
  var h='<button class="close" onclick="location.hash=\'\'">关闭</button><div class="id">'+esc(e.id)+'</div><h2>'+esc(e.summary||'（无摘要）')+'</h2>';
  h+='<h3>用户原话</h3>'+(e.note?'<div class="quote">'+esc(e.note)+'</div>':'<div class="empty">（无原话）</div>');
  (e.merged||[]).forEach(function(m){h+='<div style="height:8px"></div><div class="who-tag">并入 '+esc(m.id)+'</div><div class="quote">'+esc(m.note||m.summary)+'</div>'});
  if(MODE==='处理'){
    h+='<h3>错误项</h3>';
    var its=e.items||[];
    if(!its.length)h+='<div class="empty">尚未拆项</div>';
    its.forEach(function(i){
      h+='<table style="margin-bottom:10px">'+[['项',i.no+'　'+(i.desc||'')],['当前步骤',i.step],['结论',i.verdict],['依据',i.basis],['谁错',i.who],['主因',i.cause],['对策',i.countermeasure],['执行证据',i.result&&typeof i.result==='object'?JSON.stringify(i.result):i.result]].filter(function(r){return r[1]}).map(function(r){return '<tr><td>'+r[0]+'</td><td>'+esc(r[1])+'</td></tr>'}).join('')+'</table>';
    });
  }
  return h;
}
function route(){
  var id=decodeURIComponent(location.hash.slice(1)),e=D.find(function(x){return x.id===id});
  var d=document.getElementById('detail'),m=document.getElementById('mask');
  if(e){d.innerHTML=detail(e);d.scrollTop=0;d.classList.add('open');m.classList.add('open')}else{d.classList.remove('open');m.classList.remove('open')}
}
document.getElementById('mask').onclick=function(){location.hash=''};
document.addEventListener('keydown',function(k){if(k.key==='Escape')location.hash=''});
window.addEventListener('hashchange',route);
render();route();
</script>
</body>
</html>
"""


FLOW = """<section class="flow"><h2>错误怎么进来、到哪去</h2><div class="fl">
<div class="col">
<div class="box"><b>AI 的错</b><span>你输入 /error-log ＋一句话；或你在对话里批评，AI 提议、你确认</span></div>
<div class="box"><b>closeday 反馈的错</b><span>closeday 测出不过、由过变不过，脚本自动登记</span></div>
<div class="box"><b>人的错</b><span>AI 从会话里发现信号后提议，你确认后登记</span></div>
</div>
<div class="arr">→</div>
<div class="col"><div class="box key"><b>登记一条到 jsonl</b><span>record.py 写入纠错台账，一行一条；本页读取：</span>__FILES__</div></div>
<div class="arr">→</div>
<div class="col">
<div class="box"><b>本页展示</b><span>按 AI 的错、closeday 反馈的错、人的错分组</span></div>
<div class="box key"><b>处理环输入</b><span>取「待查」的条目：核实、归因、定对策和闸门</span></div>
</div>
</div></section>"""


def render(out=None):
    for mode in PAGES:
        last = render_one(mode)
    return DIR


def render_one(mode):
    out = DIR / PAGES[mode]
    title = "错误" + mode
    nav = "".join(f'<span>错误{m}</span>' if m == mode else f'<a href="{f}">错误{m}</a>' for m, f in PAGES.items())
    rows = load_all()
    data = [e for _, _, e in rows]
    files = sorted({str(f.relative_to(PRIVATE)) for f, _, _ in rows}) or ["personal/纠错/（暂无文件）"]
    flow = FLOW.replace("__FILES__", "".join(f"<code>SAI-private/{x}</code><br>" for x in files))
    js = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = (PAGE.replace("__DATA__", js)
            .replace("__SRC__", json.dumps(SOURCES, ensure_ascii=False))
            .replace("__FLOW__", flow if mode == "收集" else "")
            .replace("__TITLE__", title).replace("__MODE__", mode).replace("__NAV__", nav))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    a = ap.parse_args()
    print(f"已生成 {render()}")
