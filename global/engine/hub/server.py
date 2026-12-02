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


def tree(root: Path) -> list[dict]:
    items = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(filenames):
            if Path(f).suffix.lower() in DOC_EXT:
                rel = (Path(dirpath) / f).relative_to(root).as_posix()
                items.append({"path": rel})
    items.sort(key=lambda x: (x["path"].count("/"), x["path"]))
    return items


SHELL = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SAI 中台</title>
<style>
:root{--bg:#17161a;--fg:#ebe8e1;--sub:#a09b92;--line:#35333a;--card:#1f1e23;--acc:#e39a78}
html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);font-family:-apple-system,"PingFang SC",sans-serif;font-size:14px}
#side{position:fixed;top:0;left:0;bottom:0;width:300px;overflow:auto;border-right:1px solid var(--line);padding:12px 10px;box-sizing:border-box}
#side h1{font-size:15px;margin:0 0 4px}#side .tip{color:var(--sub);font-size:12px;margin-bottom:10px}
#side h2{font-size:13px;color:var(--acc);margin:14px 0 4px}
#side a{display:block;color:var(--fg);text-decoration:none;padding:3px 6px;border-radius:4px;word-break:break-all}
#side a:hover{background:var(--card)}#side a.on{background:var(--line)}
#side .dir{color:var(--sub);font-size:12px;margin:8px 0 2px 2px}
#main{position:fixed;top:0;left:300px;right:0;bottom:0}iframe{width:100%;height:100%;border:0;background:var(--bg)}
@media (max-width:700px){#side{position:static;width:auto;border-right:0;border-bottom:1px solid var(--line)}#main{position:static;height:80vh}}
</style></head><body>
<nav id="side"><h1>SAI 中台</h1><div class="tip">草图 · 只读</div><div id="list"></div></nav>
<main id="main"><iframe id="view" name="view"></iframe></main>
<script>
fetch('/api/tree').then(r=>r.json()).then(d=>{
  const L=document.getElementById('list');
  for(const [root,items] of Object.entries(d)){
    const h=document.createElement('h2');h.textContent=root;L.appendChild(h);
    let last=null;
    for(const it of items){
      const i=it.path.lastIndexOf('/'),dir=i<0?'':it.path.slice(0,i);
      if(dir!==last){const s=document.createElement('div');s.className='dir';s.textContent=dir||'（根目录）';L.appendChild(s);last=dir}
      const a=document.createElement('a');a.textContent=it.path.slice(i+1);
      a.href='/f/'+encodeURIComponent(root)+'/'+it.path.split('/').map(encodeURIComponent).join('/');
      a.target='view';a.onclick=()=>{document.querySelectorAll('#side a.on').forEach(x=>x.classList.remove('on'));a.classList.add('on');location.hash=root+'/'+it.path};
      L.appendChild(a);
      if(location.hash.slice(1)===decodeURIComponent(root+'/'+it.path)){a.click()}
    }
  }
});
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
            data = {name: tree(r) for name, r in roots().items()}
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
