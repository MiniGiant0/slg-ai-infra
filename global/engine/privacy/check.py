#!/usr/bin/env python3
"""公私分流检查：查暂存区，按 docs/设计/仓库与文档/分层规格.html 第四、五节拦不该进本仓的内容。

用法：
  python3 -I check.py --mode public  [--repo PATH]   # 公开仓 pre-commit
  python3 -I check.py --mode private [--repo PATH]   # 私有仓 pre-commit
退出码 0 放行，1 拦截，2 用法或环境错误。

注意：本文件里的正则故意写成不会匹配自身的形式（如 `/Users\\/`），改动时保持这一点。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PUBLIC_ALLOW_PREFIXES = ("docs/", "global/", "install/", ".githooks/")
PUBLIC_ALLOW_FILES = {"README.md", "LICENSE", ".gitignore"}

SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "私钥"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "API key（sk-）"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS key"),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"), "Slack token"),
]
PUBLIC_PATTERNS = [
    (re.compile(r"/Users\/[^/\s]+"), "macOS 家目录绝对路径"),
    (re.compile(r"/home\/[^/\s]+"), "Linux 家目录绝对路径"),
    (re.compile(r"/Volumes\/[^/\s]+"), "挂载盘路径"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "邮箱"),
]
EMAIL_OK = re.compile(r"(noreply@|@users\.noreply\.github\.com$|@example\.(com|org)$)")
PRIVATE_LAYER_BY_PREFIX = {"personal/": "个人", "projects/": "项目"}


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def staged_files(repo: Path) -> list[str]:
    out = git(repo, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    return [p for p in out.decode("utf-8").split("\0") if p]


def staged_text(repo: Path, path: str) -> str | None:
    data = git(repo, "show", f":{path}")
    if b"\0" in data[:8192]:
        return None  # 二进制不做文本扫描
    return data.decode("utf-8", errors="replace")


def load_list(name: str) -> list[str] | None:
    """读私有仓里的词表（一行一个，# 注释）。私有仓根取 SAI_PRIVATE，缺省为与公开仓同级的 SAI-private。"""
    root = Path(os.environ.get("SAI_PRIVATE") or Path(__file__).resolve().parents[3].parent / "SAI-private")
    f = root / name
    if not f.is_file():
        return None
    words = []
    for ln in f.read_text("utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            words.append(ln.lower())
    return words


def json_layers(text: str) -> list[str]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    found: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("layer"), str):
                found.append(x["layer"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(data)
    return found


def check_public(repo: Path, files: list[str]) -> list[str]:
    errs: list[str] = []
    deny = load_list("公仓禁入词.txt")
    if deny is None:
        return ["找不到私有仓禁入词表（SAI_PRIVATE/公仓禁入词.txt），公开仓提交一律拦截"]
    for p in files:
        if p not in PUBLIC_ALLOW_FILES and not p.startswith(PUBLIC_ALLOW_PREFIXES):
            errs.append(f"{p}: 不在公开仓白名单路径内")
            continue
        text = staged_text(repo, p)
        if text is None:
            continue
        low_path = p.lower()
        for w in deny:
            if w in low_path:
                errs.append(f"{p}: 路径含禁入词「{w}」")
        for i, line in enumerate(text.splitlines(), 1):
            for rx, name in SECRET_PATTERNS:
                if rx.search(line):
                    errs.append(f"{p}:{i}: {name}")
            for rx, name in PUBLIC_PATTERNS:
                for m in rx.finditer(line):
                    if name == "邮箱" and EMAIL_OK.search(m.group(0)):
                        continue
                    errs.append(f"{p}:{i}: {name}「{m.group(0)}」")
            low = line.lower()
            for w in deny:
                if w in low:
                    errs.append(f"{p}:{i}: 禁入词「{w}」")
        if p.endswith(".json"):
            for v in json_layers(text):
                if v != "通用":
                    errs.append(f"{p}: layer=「{v}」，公开仓只允许「通用」")
    return errs


def check_private(repo: Path, files: list[str]) -> list[str]:
    errs: list[str] = []
    bad = load_list("私仓禁入路径.txt")
    if bad is None:
        return ["找不到私仓禁入路径表（SAI_PRIVATE/私仓禁入路径.txt），私有仓提交一律拦截"]
    for p in files:
        segs = [s.lower() for s in p.split("/")]
        hit = next((w for w in bad if w in segs), None)
        if hit:
            errs.append(f"{p}: 路径含禁入目录「{hit}」（第三方版权源码等），任何仓库都不进")
            continue
        text = staged_text(repo, p)
        if text is None:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for rx, name in SECRET_PATTERNS:
                if rx.search(line):
                    errs.append(f"{p}:{i}: {name}")
        if p.endswith(".json"):
            want = next((v for k, v in PRIVATE_LAYER_BY_PREFIX.items() if p.startswith(k)), None)
            for v in json_layers(text):
                if want and v != want:
                    errs.append(f"{p}: layer=「{v}」，所在目录要求「{want}」")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("public", "private"), required=True)
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    try:
        files = staged_files(repo)
    except subprocess.CalledProcessError as e:
        print(f"公私分流检查：git 出错：{e}", file=sys.stderr)
        return 2
    errs = check_public(repo, files) if a.mode == "public" else check_private(repo, files)
    if errs:
        print(f"公私分流检查（{a.mode}）拦截 {len(errs)} 处，规格见 docs/设计/仓库与文档/分层规格.html：", file=sys.stderr)
        for e in errs:
            print("  " + e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
