#!/usr/bin/env python3
"""纠错台账展示页生成：读台账 jsonl，生成可直接用浏览器打开的展示页（数据内嵌，不需起服务）。

规则源：docs/设计/规则方案页/错误闭环方案.html 第二节「收集·展示」。
输出：私有仓 personal/docs/设计/错误闭环方案/错误收集.html（生成物，勿手改；record.py 每次写入后自动重出）。
用法：view.py [--out 路径]
"""
import argparse, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record import PRIVATE, SOURCES, load_all  # noqa: E402

OUT = PRIVATE / "personal/docs/设计/错误闭环方案/错误收集.html"

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>错误收集</title>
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
<h1>错误收集</h1>
<p class="sub">纠错台账的展示页：按谁错分组，点一条看详情与上下文。由 global/engine/errors/view.py 读台账生成，每次记录后自动重出；条目内容只在浏览器里看。</p>
</article>
<div class="sub">生成时间 __GEN__</div>
<div class="kpis" id="kpis"></div>
<div class="bar" id="filter"></div>
<div id="groups"></div>
</main>
<div id="mask"></div>
<aside id="detail" aria-modal="true" role="dialog"></aside>
<script type="application/json" id="data">__DATA__</script>
<script>
var D=JSON.parse(document.getElementById('data').textContent);
var SRC=__SRC__;
var ST=['待确认','待查','处理中','已结','已否决'];
var WHO=[['AI','AI 的错'],['人','人的错'],['待定','待定（谁错未定）']];
var cur='全部';
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function st(s){return '<span class="st s-'+esc(s)+'">'+esc(s)+'</span>'}
function kpis(){
  var n=function(f){return D.filter(f).length};
  var h=[['总数',D.length],['AI 的错',n(function(e){return e.who==='AI'})],['人的错',n(function(e){return e.who==='人'})],['待查',n(function(e){return e.status==='待查'})],['待确认',n(function(e){return e.status==='待确认'})]];
  document.getElementById('kpis').innerHTML=h.map(function(k){return '<div class="kpi"><b>'+k[1]+'</b><span>'+k[0]+'</span></div>'}).join('');
  var f=['全部'].concat(ST.filter(function(s){return D.some(function(e){return e.status===s})}));
  var bar=document.getElementById('filter');
  bar.innerHTML=f.map(function(s){return '<button class="'+(s===cur?'on':'')+'" data-s="'+esc(s)+'">'+esc(s)+'</button>'}).join('');
  bar.querySelectorAll('button').forEach(function(b){b.onclick=function(){cur=b.dataset.s;render()}});
}
function render(){
  kpis();
  var html='';
  WHO.forEach(function(w){
    var es=D.filter(function(e){return e.who===w[0]&&(cur==='全部'||e.status===cur)}).sort(function(a,b){return a.id<b.id?1:-1});
    if(w[0]==='待定'&&!es.length)return;
    html+='<section class="group"><h2>'+w[1]+'<small>'+es.length+' 条</small></h2>';
    html+=es.length?es.map(function(e){return '<div class="row" data-id="'+esc(e.id)+'"><span class="id">'+esc(e.id)+'</span>'+st(e.status)+'<span class="sum">'+esc(e.summary||e.note||'（无摘要）')+'</span><span class="src">'+esc(SRC[e.source]||e.source)+'</span></div>'}).join(''):'<div class="empty">暂无</div>';
    html+='</section>';
  });
  var g=document.getElementById('groups');g.innerHTML=html;
  g.querySelectorAll('.row').forEach(function(r){r.onclick=function(){location.hash=r.dataset.id}});
}
function msg(label,text){
  if(!text)return '';
  var id='m'+Math.random().toString(36).slice(2);
  return '<div class="who-tag">'+label+'</div><div class="msg" id="'+id+'">'+esc(text)+'</div><button class="more" onclick="document.getElementById(\''+id+'\').classList.toggle(\'full\')">展开／收起</button>';
}
function detail(e){
  var ev=e.evidence||{},rv=ev.rules_ver||{};
  var h='<button class="close" onclick="location.hash=\'\'">关闭</button><div class="id">'+esc(e.id)+'</div><h2>'+esc(e.summary||'（无摘要）')+'</h2>';
  h+='<table>';
  [['谁错',e.who+'（收集时的说法，最终以处理环各项为准）'],['状态',e.status],['来源',SRC[e.source]||e.source],['层',e.layer],['记录时间',e.at],['客户端',ev.client],['模型',ev.model],['会话',ev.session],['目录',ev.cwd],['规则版本',Object.keys(rv).map(function(k){return k+' '+rv[k]}).join('，')]].forEach(function(r){if(r[1])h+='<tr><td>'+r[0]+'</td><td>'+esc(r[1])+'</td></tr>'});
  h+='</table>';
  h+='<h3>用户原话</h3>'+(e.note?'<div class="quote">'+esc(e.note)+'</div>':'<div class="empty">（只输了命令，没写话）</div>');
  if(e.source==='ai-user'){
    h+='<h3>上下文</h3>'+msg('出错回复之前的用户消息',ev.prev_user)+'<div style="height:10px"></div>'+msg('出错的 AI 回复'+(ev.reply_at?'（'+ev.reply_at+'）':''),ev.reply);
  }else if(e.source==='human'){
    h+='<h3>上下文</h3><table><tr><td>信号</td><td>'+esc(ev.signal)+'</td></tr></table>'+(ev.quotes||[]).map(function(q,i){return msg('原话 '+(i+1),q)}).join('')+msg('用户确认',ev.confirm);
  }else if(e.source==='verify'){
    h+='<h3>上下文</h3><table>'+[['题号',ev.question],['题版本',ev.question_ver],['运行号',ev.run],['通过率',ev.rate],['存档',ev.archive]].map(function(r){return '<tr><td>'+r[0]+'</td><td>'+esc(r[1])+'</td></tr>'}).join('')+'</table>';
  }
  if(ev.extra&&ev.extra.length)h+='<h3>补充事实</h3><ul>'+ev.extra.map(function(x){return '<li>'+esc(x)+'</li>'}).join('')+'</ul>';
  if(ev.gaps&&ev.gaps.length)h+='<h3>证据缺口（已过滤机密）</h3><ul>'+ev.gaps.map(function(x){return '<li>'+esc(x)+'</li>'}).join('')+'</ul>';
  h+='<h3>处理结果</h3>'+((e.items&&e.items.length)?'<table>'+e.items.map(function(it){return '<tr><td>项 '+esc(it.no||'')+'</td><td>'+esc(JSON.stringify(it))+'</td></tr>'}).join('')+'</table>':'<div class="empty">尚未处理（处理环核实后在这里出现：成立与否、归因、对策、闸门、题）</div>');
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


def render(out=OUT):
    from datetime import datetime
    data = [e for _, _, e in load_all()]
    js = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = (PAGE.replace("__DATA__", js)
            .replace("__SRC__", json.dumps(SOURCES, ensure_ascii=False))
            .replace("__GEN__", datetime.now().strftime("%Y-%m-%d %H:%M")))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    a = ap.parse_args()
    print(f"已生成 {render(Path(a.out) if a.out else OUT)}")
