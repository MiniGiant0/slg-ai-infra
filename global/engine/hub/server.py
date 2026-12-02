#!/usr/bin/env python3
"""SAI 中台（草图）：只读浏览两仓的文档。

- 只绑 127.0.0.1，只读，不写任何文件。
- 根目录来自环境变量：SAI_HOME（缺省为本文件往上三级，即公开仓根）、SAI_PRIVATE（缺省为与公开仓同级的 SAI-private）。
- 左侧只列各根下的 .html（文档格式规格：给人看的源一律是 HTML，md 是给 AI 的生成物，中台不列）。

用法：python3 -I server.py [--port 3700]
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOC_EXT = {".html"}
SKIP_DIRS = {".git", "__pycache__", "node_modules"}


def roots() -> dict[str, Path]:
    pub = Path(os.environ.get("SAI_HOME") or HERE.parents[2])
    pri = Path(os.environ.get("SAI_PRIVATE") or pub.parent / "SAI-private")
    out = {"SAI": pub}
    if pri.is_dir():
        out["SAI-private"] = pri
    return out


def tree(root: Path) -> list[str]:
    """root 下全部 .html 的相对路径（posix）。排序与分组交给前端。"""
    items = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            if Path(f).suffix.lower() in DOC_EXT:
                items.append((Path(dirpath) / f).relative_to(root).as_posix())
    items.sort()
    return items


def tree_payload() -> dict:
    """/api/tree：{"top": 两仓共同父目录名, "roots": {根名: [相对路径, ...]}}。"""
    rs = roots()
    return {"top": rs["SAI"].resolve().parent.name, "roots": {name: tree(r) for name, r in rs.items()}}


SHELL = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SAI 中台</title>
<style>
:root{--bg:#17161a;--fg:#ebe8e1;--sub:#a09b92;--line:#35333a;--card:#1f1e23;--acc:#e39a78}
html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);font-family:-apple-system,"PingFang SC",sans-serif;font-size:14px}
#side{position:fixed;top:0;left:0;bottom:0;width:300px;overflow-y:auto;overflow-x:hidden;border-right:1px solid var(--line);padding:12px 8px;box-sizing:border-box}
#side h1{font-size:15px;margin:0 0 4px}#side .tip{color:var(--sub);font-size:12px}
#bar{display:flex;gap:6px;margin:8px 0 8px}
#bar button{background:var(--card);color:var(--sub);border:1px solid var(--line);border-radius:4px;font-size:12px;padding:2px 8px;cursor:pointer}
#bar button:hover{color:var(--fg)}
#list{min-width:0}
.row{display:flex;align-items:center;min-width:0;padding:2px 6px 2px 2px;border-radius:4px;cursor:pointer;color:var(--fg);text-decoration:none;user-select:none}
.row:hover{background:var(--card)}
.row.on{background:var(--line)}
.row .arr{flex:0 0 14px;width:14px;color:var(--sub);font-size:11px;text-align:center}
.row .nm{flex:1 1 auto;min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.folder>.row .nm{color:var(--sub)}
.folder>.kids{display:none;margin-left:8px;padding-left:7px;border-left:1px solid var(--line)}
.folder.open>.kids{display:block}
#main{position:fixed;top:0;left:300px;right:0;bottom:0}iframe{width:100%;height:100%;border:0;background:var(--bg)}
@media (max-width:700px){#side{position:static;width:auto;max-height:45vh;border-right:0;border-bottom:1px solid var(--line)}#main{position:static;height:80vh}}
</style></head><body>
<nav id="side"><h1>SAI 中台</h1><div class="tip">草图 · 只读</div>
<div id="bar"><button id="collapseAll" type="button">全部折叠</button><button id="expandAll" type="button">全部展开</button></div>
<div id="list"></div></nav>
<main id="main"><iframe id="view" name="view"></iframe></main>
<script>
(function(){
const KEY='sai-hub-open';
const L=document.getElementById('list'),V=document.getElementById('view');
const folders=new Map();   // key -> .folder 元素；key 为 '' (顶层) 或 '根名/子目录…'
const files=new Map();     // '根名/相对路径' -> 行元素
let defaults=[];
function load(){try{const v=JSON.parse(localStorage.getItem(KEY));if(Array.isArray(v))return new Set(v)}catch(e){}return new Set(defaults)}
function save(){try{const a=[];folders.forEach((el,k)=>{if(el.classList.contains('open'))a.push(k)});localStorage.setItem(KEY,JSON.stringify(a))}catch(e){}}
function cmp(a,b){return a.localeCompare(b,'zh-CN')}
function node(){return {dirs:new Map(),files:[]}}
function build(top,roots){
  const t=node();
  for(const r of Object.keys(roots)){
    const n=node();t.dirs.set(r,n);
    for(const p of roots[r]){
      const parts=p.split('/');let cur=n;
      for(let i=0;i<parts.length-1;i++){if(!cur.dirs.has(parts[i]))cur.dirs.set(parts[i],node());cur=cur.dirs.get(parts[i])}
      cur.files.push({name:parts[parts.length-1],root:r,path:p});
    }
  }
  return t;
}
function row(cls,arrow,label,title){
  const d=document.createElement(cls==='file'?'a':'div');d.className='row';
  const a=document.createElement('span');a.className='arr';a.textContent=arrow;
  const s=document.createElement('span');s.className='nm';s.textContent=label;
  d.title=title;d.appendChild(a);d.appendChild(s);return d;
}
function renderFolder(name,key,n,open){
  const f=document.createElement('div');f.className='folder';
  const r=row('folder','',name,key||name);
  const kids=document.createElement('div');kids.className='kids';
  f.appendChild(r);f.appendChild(kids);folders.set(key,f);
  setOpen(f,open.has(key));
  r.onclick=()=>{setOpen(f,!f.classList.contains('open'));save()};
  for(const dn of [...n.dirs.keys()].sort(cmp)){
    kids.appendChild(renderFolder(dn,key===''?dn:key+'/'+dn,n.dirs.get(dn),open));
  }
  for(const it of n.files.sort((a,b)=>cmp(a.name,b.name))){
    const id=it.root+'/'+it.path;
    const a=row('file','',it.name.replace(/\.html$/i,''),id);
    a.href='/f/'+encodeURIComponent(it.root)+'/'+it.path.split('/').map(encodeURIComponent).join('/');
    a.target='view';
    a.onclick=()=>{mark(id);history.replaceState(null,'','#'+id.split('/').map(encodeURIComponent).join('/'))};
    files.set(id,a);kids.appendChild(a);
  }
  return f;
}
function setOpen(f,on){f.classList.toggle('open',on);f.firstChild.firstChild.textContent=on?'▾':'▸'}
function mark(id){files.forEach(x=>x.classList.remove('on'));const a=files.get(id);if(a)a.classList.add('on')}
function hashId(){try{return decodeURIComponent(location.hash.slice(1))}catch(e){return ''}}
function openFromHash(){
  const id=hashId(),a=files.get(id);if(!a)return;
  const parts=id.split('/');setOpen(folders.get(''),true);
  for(let i=1;i<parts.length;i++){const f=folders.get(parts.slice(0,i).join('/'));if(f)setOpen(f,true)}
  save();mark(id);V.src=a.href;a.scrollIntoView({block:'nearest'});
}
document.getElementById('collapseAll').onclick=()=>{folders.forEach((f,k)=>setOpen(f,k===''));save()};
document.getElementById('expandAll').onclick=()=>{folders.forEach(f=>setOpen(f,true));save()};
window.addEventListener('hashchange',openFromHash);
fetch('/api/tree').then(r=>r.json()).then(d=>{
  defaults=[''].concat(Object.keys(d.roots));
  L.appendChild(renderFolder(d.top,'',build(d.top,d.roots),load()));
  openFromHash();
});
})();
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if path == "/":
            return self.send(200, SHELL.encode(), "text/html; charset=utf-8")
        if path == "/api/tree":
            data = tree_payload()
            return self.send(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if path.startswith("/f/"):
            rest = path[3:]
            name, _, rel = rest.partition("/")
            base = roots().get(name)
            if base is None:
                return self.send(404, b"no such root", "text/plain")
            target = (base / rel).resolve()
            if base.resolve() not in target.parents or not target.is_file():
                return self.send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            return self.send(200, target.read_bytes(), ctype)
        return self.send(404, b"not found", "text/plain")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=3700)
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    print(f"SAI 中台（草图）: http://127.0.0.1:{a.port}  根目录: " + ", ".join(f"{k}={v}" for k, v in roots().items()), flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
