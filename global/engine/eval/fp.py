"""被测对象指纹（《#3 规则 eval 全流程与规则题同步》第五节）：指纹的唯一实现。

用法：python3 -I global/engine/eval/fp.py <子命令>
  affected [--ids Q-1 ...]   列出受影响题：没有 basis 的题（新增）＋ basis 与当前指纹不符的非退役题；有就退出码 1
  stamp (--ids Q-1 ... | --all)  把当前指纹写进题的 basis；只在逐题复核后调用
  show <规则ID|skill:名|hook:名>  打印当前指纹
  snapshot（函数）            两仓暂存区物化成快照，供 rulecheck 检测用
  rules-md                   列出当场跑要注入的规则 md（有 data-id 的页面的导出 md，私有仓在前；与 closeday 快照同一规则）

指纹（sha256 取前 12 位）：
  规则条目  data-id 元素的完整正文：去注释、去标签、解码实体、空白折叠；改样式、锚点、注释不变
  依赖      条目正文引用的其他规则 ID，取传递闭包（防环），各记条目指纹；带 input.skill 的题另加该技能 SKILL.md
            正文引用的规则 ID 及其闭包（S26）
  技能      各层技能根（skill_roots）下 <名>/ 的全部文件，加 SKILL.md 里 sai-skill-deps 声明的目录外依赖（公开仓相对路径），
            相对路径＋内容按路径排序合并（S33）
  钩子      hooks/run.py、被测钩子脚本、登记配置 user-hooks.json、钩子目录里未登记为钩子的共用模块，合并
  题        题 JSON 去掉 basis、status、history 后规范化（qfp）
题的 basis：{"rule":{ID:指纹}, "deps":{ID:指纹}, "skill":{名:指纹}, "hook":{名:指纹}}，记最后一次复核时依据的版本。
"""
import argparse, hashlib, html, json, os, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PUBLIC = HERE.parents[2]
PREFIX_PAGE = "docs/设计/仓库与文档/规则规格.html"


def prefixes(public: Path = PUBLIC) -> str:
    """规则 ID 前缀只在《规则规格》Z1 的 data-schema="前缀" 表定义一处；fp、rulecheck 都从这里取。"""
    t = (public / PREFIX_PAGE).read_text(encoding="utf-8")
    m = re.search(r'<table data-schema="前缀">(.*?)</table>', t, re.S)
    if not m:
        sys.exit(f"《规则规格》缺 data-schema=\"前缀\" 表：{public / PREFIX_PAGE}")
    return "".join(re.findall(r"<tr><td>([A-Z])</td>", m.group(1)))


PFX = prefixes()
ID = re.compile(rf"(?<![A-Za-z0-9_-])([{PFX}][0-9]+)(?![A-Za-z0-9_])")
OPEN = re.compile(rf'<([a-zA-Z][a-zA-Z0-9]*)\b[^>]*\sdata-id="([{PFX}][0-9]+)"[^>]*>')
TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?(/?)>")
COMMENT = re.compile(r"<!--.*?-->", re.S)
STRIP = re.compile(r"<(style|script)\b.*?</\1>|<[^>]+>", re.S)
VOID = {"br", "hr", "img", "input", "meta", "link", "wbr", "col"}
KEYS = ("rule", "deps", "skill", "hook")


def h(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def private_root():
    return PUBLIC.parent / "SAI-private"


def pages(public: Path, private: Path):
    yield from sorted((public / "docs").rglob("*.html"))
    yield from (p for p in sorted((private / "personal/docs").rglob("*.html")) if "交接" not in p.parts)
    for d in sorted((private / "projects").glob("*/docs")):  # 项目层（《技能规格》J3、《分层规格》）
        yield from (p for p in sorted(d.rglob("*.html")) if "交接" not in p.parts)


def element_body(text: str, start: int, end: int, tag: str) -> str:
    """从开标签结束处起，找同名标签配对的闭标签，返回中间内容。"""
    depth, pos = 1, end
    for m in TAG.finditer(text, end):
        name = m.group(2).lower()
        if name != tag or name in VOID or m.group(3):
            continue
        depth += -1 if m.group(1) else 1
        if depth == 0:
            return text[end:m.start()]
        pos = m.end()
    return text[end:]


def norm(fragment: str) -> str:
    t = STRIP.sub(" ", COMMENT.sub(" ", fragment))
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


class Rules:
    """两仓页面里的规则条目正文；同一 ID 多处定义时全部收集（重复定义由 rulecheck 判）。"""

    def __init__(self, public=PUBLIC, private=None):
        private = private or private_root()
        self.public, self.body = public, {}
        for p in pages(public, private):
            t = p.read_text(encoding="utf-8")
            for m in OPEN.finditer(t):
                self.body.setdefault(m.group(2), []).append(norm(element_body(t, m.start(), m.end(), m.group(1).lower())))

    def fp(self, rid):
        b = self.body.get(rid)
        return h("\n\x00\n".join(b).encode()) if b else None

    def deps(self, rid):
        seen, todo = set(), [rid]
        while todo:
            r = todo.pop()
            for x in ID.findall(" ".join(self.body.get(r, []))):
                if x != rid and x not in seen and x in self.body:
                    seen.add(x); todo.append(x)
        return sorted(seen)


def files_fp(paths, base: Path):
    d = hashlib.sha256()
    for p in sorted(paths):
        d.update(str(p.relative_to(base)).encode() + b"\0" + p.read_bytes() + b"\0")
    return d.hexdigest()[:12]


DEPS = re.compile(r"^<!-- sai-skill-deps: (.*?) -->$", re.M)


def paired_private(public: Path) -> Path:
    """与 public 配对的私有仓：快照里是同级「私有仓」，真实仓是 SAI-private。"""
    snap = public.parent / "私有仓"
    return snap if public.name == "公开仓" and snap.is_dir() else public.parent / "SAI-private"


def skill_roots(public=PUBLIC, private=None):
    """各层技能根（《技能规格》J3）：通用 global/skills，个人 personal/skills，项目 projects/<名>/skills。"""
    private = private or paired_private(public)
    return [public / "global/skills", private / "personal/skills", *sorted((private / "projects").glob("*/skills"))]


def skill_dir(name, public=PUBLIC, private=None) -> Path:
    for r in skill_roots(public, private):
        if (r / name / "SKILL.md").is_file():
            return r / name
    return public / "global/skills" / name


def skill_deps(name, public=PUBLIC):
    """SKILL.md 里声明的目录外依赖（公开仓相对路径）；源头是技能源 HTML 的 sai-skill-deps，导出时写进 SKILL.md。"""
    f = skill_dir(name, public) / "SKILL.md"
    m = DEPS.search(f.read_text(encoding="utf-8")) if f.is_file() else None
    return m.group(1).split() if m else []


def skill_fp(name, public=PUBLIC):
    root = skill_dir(name, public)
    fs = [p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    if not fs:
        return None
    d = hashlib.sha256()
    deps = [(f"deps/{r}", public / r) for r in skill_deps(name, public)]
    for rel, p in sorted([(str(p.relative_to(root)), p) for p in fs] + deps):
        d.update(rel.encode() + b"\0" + (p.read_bytes() if p.is_file() else b"<missing>") + b"\0")
    return d.hexdigest()[:12]


def skill_rule_refs(name, rules):
    """技能 SKILL.md 正文引用的规则 ID（只取两仓已定义的）。"""
    f = skill_dir(name, rules.public) / "SKILL.md"
    t = f.read_text(encoding="utf-8") if f.is_file() else ""
    return sorted({x for x in ID.findall(t) if x in rules.body})


def hook_fp(name, public=PUBLIC):
    root = public / "global/engine/hooks"
    script = name if name.endswith(".py") else name + ".py"
    if not (root / script).is_file():
        return None
    reg = {x["script"] for x in json.loads((root / "user-hooks.json").read_text(encoding="utf-8"))["hooks"]}
    shared = [p for p in root.glob("*.py") if p.name not in reg]  # run.py、codex_view.py 等
    return files_fp(set(shared) | {root / script, root / "user-hooks.json"}, root)


def qfp(q):
    """题内容指纹：去掉 basis、status、history 后规范化（S14、S15）。"""
    core = {k: v for k, v in q.items() if k not in ("basis", "status", "history")}
    return h(json.dumps(core, sort_keys=True, ensure_ascii=False).encode())


def skills_of(q):
    """题关联的技能：一律取 input.skill（技能 eval 框架第 1 块）。fp、closeday、覆盖表共用。"""
    s = (q.get("input") or {}).get("skill")
    return [s] if isinstance(s, str) and s.strip() else []


def reverse_of(q):
    """题的反跑目标，closeday 反跑分组、promote、verify 共用：有 reverse 按它（rule:ID 记成 ID，step:技能:步号 原样）；
    没写 reverse 的行为题按所挂规则；触发题不做反跑（技能 eval 框架第 1 块）。"""
    if q.get("type") == "触发":
        return []
    rv = q.get("reverse")
    if rv:
        return [x[5:] if x.startswith("rule:") else x for x in rv]
    return rules_of(q)


def rules_of(q):
    """题挂的规则 ID；只测技能本身的题 rule 为空，返回空列表。"""
    r = q.get("rule")
    if isinstance(r, list):
        return [x for x in r if x]
    return ID.findall(r or "")


def current(q, rules: Rules):
    rs = rules_of(q)
    inp = q.get("input") or {}
    refs = {r for s in skills_of(q) for r in skill_rule_refs(s, rules)}
    deps = sorted(({d for r in rs for d in rules.deps(r)} | refs | {d for r in refs for d in rules.deps(r)}) - set(rs))
    b = {"rule": {r: rules.fp(r) for r in rs}, "deps": {d: rules.fp(d) for d in deps}, "skill": {}, "hook": {}}
    if inp.get("skill"):
        b["skill"][inp["skill"]] = skill_fp(inp["skill"], rules.public)
    if inp.get("hook"):
        b["hook"][inp["hook"]] = hook_fp(inp["hook"], rules.public)
    return b


def diff(q, rules: Rules):
    """题的 basis 与当前不符之处；空列表＝一致。没有 basis 返回 ["无 basis"]。"""
    old = q.get("basis")
    if not isinstance(old, dict):
        return ["无 basis"]
    now, out = current(q, rules), []
    for k in KEYS:
        o, n = old.get(k) or {}, now[k]
        for x in sorted(set(o) | set(n)):
            if o.get(x) != n.get(x):
                out.append(f"{k}:{x} {o.get(x) or '无'}→{n.get(x) or '无'}")
    return out


def banks(public=PUBLIC, private=None):
    private = private or private_root()
    return sorted((public / "global/eval/题").glob("*.json")) + sorted((private / "personal/eval/题").glob("*.json")) + \
        sorted(p for d in sorted((private / "projects").glob("*/eval/题")) for p in d.glob("*.json"))


def affected(rules: Rules, ids=None, public=PUBLIC, private=None):
    for f in banks(public, private):
        for q in json.loads(f.read_text(encoding="utf-8")):
            if q.get("status") == "退役" or (ids and q.get("id") not in ids):
                continue
            d = diff(q, rules)
            if d:
                yield f, q, d


def stamp(rules: Rules, ids=None):
    done = []
    for f in banks():
        qs = json.loads(f.read_text(encoding="utf-8"))
        hit = False
        for q in qs:
            if q.get("status") != "退役" and (ids is None or q.get("id") in ids):
                q["basis"] = current(q, rules); hit = True; done.append(q["id"])
        if hit:
            f.write_text(json.dumps(qs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return done


def commits(public=PUBLIC, private=None):
    """两仓当前提交号与工作区是否有未提交改动。"""
    private = private or private_root()
    out = {}
    for name, repo in (("公开仓", public), ("私有仓", private)):
        h = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, env=git_env(repo)).stdout.strip()
        d = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, env=git_env(repo)).stdout.strip()
        out[name] = {"head": h, "dirty": bool(d)}
    return out


def ctx(qs, injected="", public=PUBLIC, private=None):
    """一次运行的输入指纹（S25）：两仓提交号、每题内容与依据指纹、实际注入上下文指纹。"""
    rules = Rules(public, private)
    return {"commits": commits(public, private), "injected": h(injected.encode()) if injected else None,
            "questions": {q["id"]: {"q": qfp(q), "basis": current(q, rules)} for q in qs}}


def rules_md(public=PUBLIC, private=None):
    private = private or private_root()
    out = []
    for p in pages(public, private):
        t = p.read_text(encoding="utf-8")
        if not OPEN.search(t):
            continue
        repo = public if p.is_relative_to(public) else private
        m = re.search(r'<meta name="sai-export" content="([^"]+)"', t)
        rel = Path(m.group(1)) if m else Path(str(p.relative_to(repo)).replace("/设计/", "/规格/", 1)).with_suffix(".md")
        out.append(str(repo / rel))
    return sorted(out, key=lambda x: (not x.startswith(str(private)), x))


def git_env(repo: Path):
    """对 repo 调 git 用的环境：git 钩子里带的 GIT_INDEX_FILE（部分提交 `git commit -- 路径` 时是本仓的临时索引）、
    GIT_DIR、GIT_WORK_TREE 只属于正在提交的仓；对另一仓调 git 时去掉，否则拿本仓索引去读另一仓，报 unable to read sha1（总步骤 ㉘）。"""
    env = dict(os.environ)
    idx = env.get("GIT_INDEX_FILE")
    if idx:
        gd = subprocess.run(["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True,
                            env={k: v for k, v in env.items() if k not in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE")}).stdout.strip()
        if not gd or not Path(idx).resolve().is_relative_to(Path(gd).resolve()):
            for k in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"):
                env.pop(k, None)
    return env


def snapshot(dest: Path, public=PUBLIC, private=None):
    """两仓暂存区物化成快照（git checkout-index），检测、指纹、题库、钩子都从这里读；返回 (公开仓快照, 私有仓快照)。
    两仓都取暂存区而不取另一仓 HEAD：跨仓改动（如公开仓改钩子、私有仓改机制题）两边先各自 git add，再先后提交，两次检测看到的是同一组输入。"""
    private = private or private_root()
    out = []
    for name, repo in (("公开仓", public), ("私有仓", private)):
        d = dest / name
        r = subprocess.run(["git", "-C", str(repo), "checkout-index", "-a", "-f", f"--prefix={d}/"], capture_output=True, text=True, env=git_env(repo))
        if r.returncode:
            raise RuntimeError(f"{name}暂存区物化失败：{r.stderr.strip()}")
        out.append(d)
    return tuple(out)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("affected"); a1.add_argument("--ids", nargs="*")
    a2 = sub.add_parser("stamp"); g = a2.add_mutually_exclusive_group(required=True)
    g.add_argument("--ids", nargs="+"); g.add_argument("--all", action="store_true")
    a3 = sub.add_parser("show"); a3.add_argument("what")
    sub.add_parser("rules-md")
    a = ap.parse_args()
    if a.cmd == "rules-md":
        print("\n".join(rules_md())); return
    rules = Rules()
    if a.cmd == "affected":
        rows = list(affected(rules, set(a.ids) if a.ids else None))
        for f, q, d in rows:
            print(f"{q['id']}\t{f.name}\t{'；'.join(d)}")
        print(f"受影响题 {len(rows)} 道")
        sys.exit(1 if rows else 0)
    if a.cmd == "stamp":
        ids = None if a.all else set(a.ids)
        done = stamp(rules, ids)
        miss = sorted(ids - set(done)) if ids else []
        print(f"已写 basis {len(done)} 道" + (f"；找不到或已退役：{' '.join(miss)}" if miss else ""))
        sys.exit(1 if miss else 0)
    w = a.what
    if w.startswith("skill:"):
        print(skill_fp(w[6:]))
    elif w.startswith("hook:"):
        print(hook_fp(w[5:]))
    else:
        print(rules.fp(w), "deps:", " ".join(rules.deps(w)) or "无")


if __name__ == "__main__":
    main()
