#!/usr/bin/env python3
"""HTML → md 导出（确定性脚本，不用 AI）。规格见 docs/设计/仓库与文档/文档格式规格.html。

- 默认映射：<某处>/设计/<子路径>.html → <某处>/规格/<子路径>.md（设计/ 下的 HTML 都要导出）。
- 工具定死位置的例外：源 HTML 用 <meta name="sai-export" content="<仓库内相对路径>"> 声明目标，不再生成映射路径。
- 只导出 <article data-export> 内的内容；带 data-noexport 的元素整块跳过。
- 导出区只允许简单标签（见 BLOCK / INLINE）；遇到其他标签（svg、script、button 等）报错，不静默丢弃。
- 技能源 HTML 可加 <meta name="sai-skill-deps" content="公开仓相对路径 …">（空格分隔）列技能目录外的依赖脚本，
  导出到 SKILL.md 生成物声明的下一行 <!-- sai-skill-deps: … -->；技能指纹（fp.py）与 closeday 快照都读这一行。
- 技能源 HTML 可加 <meta name="sai-skill-user-only" content="true">：frontmatter 写 disable-model-invocation: true，只许用户调用。
- 技能源 HTML 带 <meta name="sai-skill-retired">：SKILL.md 写一行 <!-- sai-skill-retired -->，安装器据此不装并清掉旧软链。
- 导出的 md 第一行是生成物声明；--check 时重新导出比对，并拦下没有声明的手写 md。
- 导出时删除「有生成物声明、但源 HTML 已不存在」的旧 md；--check 时只报不删。

用法：
  python3 -I export_md.py [--repo PATH]          # 导出全部
  python3 -I export_md.py [--repo PATH] --check  # 只校验，不写文件；不一致退出 1
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

HEADER = "<!-- 生成物：由 {src} 导出，勿手改。改源 HTML 后运行 python3 -I global/engine/docs/export_md.py -->"
HEADER_RX = re.compile(r"^<!-- 生成物：由 (\S+) 导出")
CONTAINER = {"section", "div", "header", "footer", "main", "article", "nav"}
BLOCK = {"h1", "h2", "h3", "h4", "p", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td",
         "pre", "blockquote", "hr"} | CONTAINER
INLINE = {"strong", "b", "em", "i", "code", "a", "br", "span", "img", "small", "sup", "sub", "mark"}
VOID = {"br", "hr", "img", "meta", "link", "input"}
SKIP_DIRS = {".git", "__pycache__", "node_modules"}


class ExportError(Exception):
    pass


class Node:
    def __init__(self, tag, attrs, parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []


class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", [])
        self.cur = self.root
        self.meta_export = None
        self.skill_desc = None
        self.skill_deps = None
        self.skill_user_only = False
        self.skill_retired = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and a.get("name") == "sai-export":
            self.meta_export = a.get("content")
        if tag == "meta" and a.get("name") == "sai-skill-description":
            self.skill_desc = a.get("content")
        if tag == "meta" and a.get("name") == "sai-skill-user-only":
            self.skill_user_only = (a.get("content") or "").strip() == "true"
        if tag == "meta" and a.get("name") == "sai-skill-retired":
            self.skill_retired = True
        if tag == "meta" and a.get("name") == "sai-skill-deps":
            self.skill_deps = " ".join((a.get("content") or "").split())
        n = Node(tag, attrs, self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.cur.tag == tag:
            self.cur = self.cur.parent

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def find_article(n):
    for c in n.children:
        if isinstance(c, Node):
            if c.tag == "article" and "data-export" in c.attrs:
                return c
            r = find_article(c)
            if r:
                return r
    return None


def inline(nodes, src, pre=False) -> str:
    out = []
    for c in nodes:
        if isinstance(c, str):
            out.append(c if pre else re.sub(r"\s+", " ", c))
            continue
        if "data-noexport" in c.attrs:
            continue
        t = c.tag
        if t not in INLINE:
            raise ExportError(f"{src}: 行内位置出现不支持的标签 <{t}>")
        inner = inline(c.children, src, pre)
        if pre:
            out.append(inner)  # 代码块里不加任何 md 标记
        elif t in ("strong", "b", "em", "i"):
            # 首尾标点挪到标记外：CommonMark 里「**……。**不」认不出加粗
            m = re.match(r"^(\W*)(.*?)(\W*)$", inner.strip(), re.S)
            lead, core, tail = m.groups() if m else ("", inner.strip(), "")
            mk = "**" if t in ("strong", "b") else "*"
            out.append(f"{lead}{mk}{core}{mk}{tail}" if core else inner)
        elif t == "code":
            out.append(f"`{inner}`")
        elif t == "a":
            out.append(f"[{inner.strip()}]({c.attrs.get('href', '')})")
        elif t == "br":
            out.append(" ")
        elif t == "img":
            out.append(f"![{c.attrs.get('alt', '')}]({c.attrs.get('src', '')})")
        else:
            out.append(inner)
    return "".join(out)


def is_block(c) -> bool:
    return isinstance(c, Node) and c.tag in BLOCK


def blocks(n, src, depth=0) -> list[str]:
    """返回 md 块列表（块之间空一行）。"""
    out: list[str] = []
    run: list = []

    def flush():
        txt = inline(run, src).strip()
        if txt:
            out.append(txt)
        run.clear()

    for c in n.children:
        if isinstance(c, Node) and "data-noexport" in c.attrs:
            continue
        if not is_block(c):
            if isinstance(c, Node) and c.tag not in INLINE:
                raise ExportError(f"{src}: 导出区出现不支持的标签 <{c.tag}>（可加 data-noexport 跳过）")
            run.append(c)
            continue
        flush()
        t = c.tag
        if t in CONTAINER:
            out.extend(blocks(c, src, depth))
        elif t in ("h1", "h2", "h3", "h4"):
            out.append("#" * int(t[1]) + " " + inline(c.children, src).strip())
        elif t == "p":
            txt = inline(c.children, src).strip()
            if txt:
                out.append(txt)
        elif t == "hr":
            out.append("---")
        elif t == "pre":
            out.append("```\n" + inline(c.children, src, pre=True).strip("\n") + "\n```")
        elif t == "blockquote":
            inner = "\n\n".join(blocks(c, src, depth))
            out.append("\n".join("> " + ln if ln else ">" for ln in inner.split("\n")))
        elif t in ("ul", "ol"):
            out.append(listing(c, src, depth))
        elif t == "table":
            out.append(table(c, src))
        else:
            raise ExportError(f"{src}: <{t}> 不能出现在这里")
    flush()
    return out


def listing(n, src, depth) -> str:
    lines = []
    k = 0
    for li in n.children:
        if not isinstance(li, Node):
            if str(li).strip():
                raise ExportError(f"{src}: 列表里有游离文字")
            continue
        if li.tag != "li":
            raise ExportError(f"{src}: 列表里出现 <{li.tag}>")
        k += 1
        mark = f"{li.attrs.get('data-step') or k}." if n.tag == "ol" else "-"
        head = [c for c in li.children if not (isinstance(c, Node) and c.tag in ("ul", "ol"))]
        subs = [c for c in li.children if isinstance(c, Node) and c.tag in ("ul", "ol")]
        if any(is_block(c) for c in head):
            raise ExportError(f"{src}: <li> 里只允许行内内容和子列表")
        lines.append("  " * depth + f"{mark} " + inline(head, src).strip())
        for s in subs:
            lines.append(listing(s, src, depth + 1))
    return "\n".join(lines)


def table(n, src) -> str:
    rows = []

    def walk(x):
        for c in x.children:
            if isinstance(c, Node):
                if c.tag == "tr":
                    cells = [cc for cc in c.children if isinstance(cc, Node) and cc.tag in ("th", "td")]
                    for cc in cells:
                        if any(is_block(z) for z in cc.children):
                            raise ExportError(f"{src}: 表格单元格里只允许行内内容")
                    rows.append([inline(cc.children, src).strip().replace("|", "\\|") for cc in cells])
                elif c.tag in ("thead", "tbody"):
                    walk(c)
                else:
                    raise ExportError(f"{src}: 表格里出现 <{c.tag}>")
    walk(n)
    if not rows:
        return ""
    w = max(len(r) for r in rows)
    rows = [r + [""] * (w - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * w]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def mirror_target(repo: Path, html_path: Path) -> Path | None:
    parts = list(html_path.relative_to(repo).parts)
    if "设计" not in parts[:-1]:
        return None
    i = len(parts) - 2 - parts[:-1][::-1].index("设计")  # 取最靠近文件的一级「设计」
    parts[i] = "规格"
    return (repo.joinpath(*parts)).with_suffix(".md")


def export_one(repo: Path, html_path: Path) -> tuple[Path, str] | None:
    p = Tree()
    p.feed(html_path.read_text("utf-8"))
    rel_src = html_path.relative_to(repo).as_posix()
    if p.meta_export:
        target = (repo / p.meta_export).resolve()
    else:
        target = mirror_target(repo, html_path)
        if target is None:
            return None  # 不在 设计/ 下、也没声明：不是方案页（如快照），不导出
        target = target.resolve()
    art = find_article(p.root)
    if art is None:
        raise ExportError(f"{rel_src}: 方案页需要 <article data-export> 标出导出区")
    if repo.resolve() not in target.parents:
        raise ExportError(f"{rel_src}: 导出目标不在仓库内")
    body = "\n\n".join(b for b in blocks(art, rel_src) if b.strip())
    front = ""
    if p.skill_deps is not None and target.name != "SKILL.md":
        raise ExportError(f"{rel_src}: sai-skill-deps 只用于导出 SKILL.md 的技能源 HTML")
    if target.name == "SKILL.md":
        # 技能文件第一行必须是 frontmatter，生成物声明放在它后面
        if not p.skill_desc:
            raise ExportError(f"{rel_src}: 导出 SKILL.md 需要 <meta name=\"sai-skill-description\">")
        front = f"---\nname: {target.parent.name}\ndescription: {json.dumps(p.skill_desc, ensure_ascii=False)}\n"
        front += "disable-model-invocation: true\n" if p.skill_user_only else ""
        front += "---\n\n"
    deps = f"\n<!-- sai-skill-deps: {p.skill_deps} -->" if p.skill_deps else ""
    deps += "\n<!-- sai-skill-retired -->" if p.skill_retired else ""  # 安装器据此不装、清旧软链（《技能规格》J3）
    return target, front + HEADER.format(src=rel_src) + deps + "\n\n" + body + "\n"


def header_line(text: str) -> str:
    """生成物声明所在行：有 frontmatter 时跳过它。"""
    lines = text.split("\n")
    if lines and lines[0] == "---":
        try:
            end = lines.index("---", 1)
        except ValueError:
            return lines[0]
        rest = [x for x in lines[end + 1:] if x.strip()]
        return rest[0] if rest else ""
    return lines[0] if lines else ""


def walk_files(repo: Path, suffix: str):
    for dp, dn, fn in os.walk(repo):
        dn[:] = sorted(d for d in dn if d not in SKIP_DIRS)
        for f in sorted(fn):
            if f.lower().endswith(suffix):
                yield Path(dp) / f


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    errs: list[str] = []
    produced: dict[Path, str] = {}
    for h in walk_files(repo, ".html"):
        try:
            r = export_one(repo, h)
        except ExportError as e:
            errs.append(str(e))
            continue
        if r:
            tgt, text = r
            if tgt in produced:
                errs.append(f"{tgt.relative_to(repo)}: 被多个 HTML 声明为导出目标")
            produced[tgt] = text
    for tgt, text in produced.items():
        rel = tgt.relative_to(repo).as_posix()
        if a.check:
            if not tgt.is_file() or tgt.read_text("utf-8") != text:
                errs.append(f"{rel}: 与源 HTML 导出结果不一致（手改过，或改了 HTML 没重新导出）")
        else:
            tgt.parent.mkdir(parents=True, exist_ok=True)
            if not tgt.is_file() or tgt.read_text("utf-8") != text:
                tgt.write_text(text, "utf-8")
                print(f"导出 {rel}")
    for md in walk_files(repo, ".md"):
        if md.resolve() not in produced:
            rel = md.relative_to(repo).as_posix()
            first = header_line(md.read_text("utf-8", errors="replace"))
            if HEADER_RX.match(first):
                if a.check:
                    errs.append(f"{rel}: 有生成物声明但源 HTML 已不存在（运行导出会删除）")
                else:
                    md.unlink()
                    print(f"删除 {rel}（源 HTML 已不存在）")
            else:
                errs.append(f"{rel}: 手写 md：md 只能由 HTML 导出")
    if errs:
        print(f"md 导出校验：{len(errs)} 处问题，规格见 docs/设计/仓库与文档/文档格式规格.html", file=sys.stderr)
        for e in errs:
            print("  " + e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
