"""改规则当场验证的脚本检测（《通用层搭建》eval 落地策略《原理与落地使用方案》「两道检查」的当场验证）。

用法：python3 -I global/engine/eval/rulecheck.py --repo <正在提交的仓库>
两仓都读：公开仓（本脚本所在仓）docs/ 与 global/eval/题，私有仓 personal/docs/、personal/eval/题 与项目层 projects/*/docs/、projects/*/eval/题。
缺省读两仓暂存区快照（fp.snapshot：本仓与另一仓都取 git add 过的内容），检测的就是将要提交的内容（S12）；--worktree 改读工作区。
  拦  1 题库每道题的 rule 指向现存或退役的规则 ID
  拦  2 本次提交新增的规则 ID（暂存区比 HEAD 多出的 data-id）至少挂一道题
  列  3 没挂题的规则（未覆盖）
  列  4 页面正文引用了未定义的规则 ID；区间写法（F1～F5、F1-F5、F1～5）展开后含未定义或已退役的 ID 也列
        （单独出现的退役 ID 不列；区间只查规则页，方案页目录 PLAN_DIRS 不查：修改规则表与步骤记录本来就会写历史）
  拦  5 题库格式：必填字段、题号不重复、取值合法、判据非空、input／history 类型（S13）
  拦  6 两仓题库里的机制题全过（调 hooks.py --check，钩子取快照里的公开仓）（S8）
  拦  8 钩子登记对账：global/engine/hooks/user-hooks.json 登记的脚本都在目录里；目录里的钩子脚本（除 run.py、codex_view.py）都已登记
  拦 11 规则重复定义（同一 ID 多处 data-id）、既现役又退役（S6）
  拦 12 现役题挂在退役规则上（S5）
  拦 13 生效题内容（去掉 basis、status、history）与 HEAD 不同却仍是「生效」（S14）
  拦 10 题的 basis 与当前指纹一致（fp.py）：规则、所引规则、技能、钩子改了，挂着的题要先复核、再 stamp；没有 basis 也拦
  拦 14 本次提交新增的技能（各层 skills/<名>/SKILL.md，《技能规格》J3）至少挂一道非退役题（input.skill 为该名）；已有技能没挂题只列
  拦 15 SKILL.md 代码片段里 $SAI／$PRIV／$E 开头的路径存在；同一片段调 .py 脚本时，--参数须在该脚本源码里（其他写法不查）；
        sai-skill-deps 声明的依赖须是公开仓里存在的文件、且不在技能目录内
  拦 16 现役题的 input.skill 指向退役技能（技能源 HTML 带 <meta name="sai-skill-retired">）或不存在的技能
  拦 17 落地闸门（《规则规格》Z5，make.py gate_errors）：只查 --repo 这一仓的本次提交索引；--worktree 时不查
  拦 18 步骤协议（《技能规格》J1）：源 HTML 带 data-step 的技能，每步五栏齐全、输入〔步N 名〕〔技能 步N 名〕指向的上游输出存在、
        跨技能引用的输出带〔格式 X〕且 X 是现存规则 ID；本次新增的技能必须带 data-step；老技能没带只列
  拦 19 提交检查自测（make.py selftest，《规则规格》Z3）：闸门与步骤协议的夹具正反例全部符合
  列  9 常驻预算：本机启动常驻读入的全局偏好 ≤ 8KB、宪章必读页（通用宪章、红线授权分工）合计 ≤ 4KB，超了只报不拦
导出一致由 export_md.py --check 负责，这里不重复。
--refs：只跑第 4 项（rule-change 第 5 步「查链」用），有问题退出码 1。
规则 ID 定义：元素上的 data-id；退役编号：元素上的 data-retired（空格分隔）。
"""
import argparse, json, os, re, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # -I 模式不自动加脚本目录
import fp  # noqa: E402
sys.path.insert(0, str(HERE.parent / "make"))
import make  # noqa: E402
PUBLIC = HERE.parents[2]
ID = rf"[{fp.PFX}][0-9]+"  # 前缀只在《规则规格》Z1 定义
DEF = re.compile(rf'data-id="({ID})"')
RET = re.compile(r'data-retired="([^"]*)"')
REF = re.compile(rf"(?<![A-Za-z0-9_-])({ID})(?![A-Za-z0-9_])")
RANGE = re.compile(rf"(?<![A-Za-z0-9_-])([{fp.PFX}])([0-9]+)\s*[～~—–-]\s*\1?([0-9]+)(?![A-Za-z0-9_])")
PLAN_DIRS = {"搭建", "任务方案页", "规则方案页", "错误闭环方案"}
TAGS = re.compile(r"<(style|script)\b.*?</\1>|<[^>]+>", re.S)
FIELDS = ("id", "rule", "layer", "type", "source", "input", "expect", "author", "status", "history")
ENUM = {"layer": {"通用", "个人", "项目"}, "type": {"机制", "行为", "触发", "真跑"}, "author": {"Claude", "Codex"}, "status": {"草稿", "生效", "退役"}}


def pages(public: Path, private: Path):
    yield from sorted((public / "docs").rglob("*.html"))
    yield from (p for p in sorted((private / "personal/docs").rglob("*.html")) if "交接" not in p.parts)
    for d in sorted((private / "projects").glob("*/docs/设计")):  # 项目层规则页（《规则规格》Z5）
        yield from (p for p in sorted(d.rglob("*.html")) if "交接" not in p.parts)


def ids(text):
    return set(DEF.findall(text)), {x for m in RET.findall(text) for x in m.split()}


def rid_key(x):
    return (x[0], int(x[1:]))


def load_rules(public: Path, private: Path):
    """规则列表：两仓页面里定义的规则 ID、退役编号、各页正文。"""
    defined, retired, texts = set(), set(), {}
    for p in pages(public, private):
        t = p.read_text(encoding="utf-8")
        d, r = ids(t)
        defined |= d; retired |= r; texts[p] = t
    return defined, retired, texts


def banks(public: Path, private: Path):
    for root in (public / "global/eval/题", private / "personal/eval/题", *sorted((private / "projects").glob("*/eval/题"))):
        for f in sorted(root.glob("*.json")):
            for q in json.loads(f.read_text(encoding="utf-8")):
                yield f, q


def load_questions(public: Path, private: Path):
    return list(banks(public, private))


def is_dangling(q, defined, retired):
    if q.get("rule") == "" and fp.skills_of(q):  # 只测技能的题：技能是否存在由第 16 项查
        return False
    return q.get("rule") not in defined | retired


REV = re.compile(rf"rule:{ID}|step:[A-Za-z][\w-]*:[0-9]+(?:\.[0-9]+)*")
SKILL_META = re.compile(r'<meta name="sai-export" content="(?:global|personal|projects/[^/"]+)/skills/([^/"]+)/SKILL\.md">')


def skill_sources(pub: Path, priv: Path):
    """技能名 → 源 HTML 文本（两仓 docs 下声明导出到各层 skills/ 的页）。"""
    out = {}
    for root in (pub / "docs", priv / "personal/docs", *sorted((priv / "projects").glob("*/docs"))):
        for h in sorted(root.rglob("*.html")):
            t = h.read_text(encoding="utf-8")
            m = SKILL_META.search(t)
            if m:
                out[m.group(1)] = t
    return out


def skills(pub: Path, priv: Path):
    """技能名 → 是否退役（源 HTML 带 sai-skill-retired）；以各层 skills/ 下有 SKILL.md 的目录为准（《技能规格》J3）。"""
    out = {p.parent.name: False for r in fp.skill_roots(pub, priv) for p in r.glob("*/SKILL.md")}
    for n, t in skill_sources(pub, priv).items():
        if 'name="sai-skill-retired"' in t:
            out[n] = True
    return out


STEP_HEAD = re.compile(r"^(\d+)\. \*\*(.+?)\*\*\s*$")
TOP_ITEM = re.compile(r"^(\d+)\. ")
COLS = ("输入", "操作", "输出", "验证", "时限")
BRACKET = re.compile(r"〔([^〔〕]*)〕")
REF_BODY = re.compile(r"^(?:([A-Za-z][\w-]*) )?步(\d+) (.+)$")
FMT = re.compile(r"〔格式 ([A-Z][0-9]+)〕")


def parse_steps(md: str):
    """SKILL.md「## 步骤」节 → ({步号: {"name", 栏名: 文本}}, 问题列表)。只认《技能规格》J1 写法：
    一级编号项是加粗步名，其下「  - 输入：…」等五项。一级编号项不是这种写法、步号重复，都记问题。"""
    out, probs, cur, on = {}, [], None, False
    for l in md.split("\n"):
        if l.startswith("## "):
            on = l.strip() == "## 步骤"; cur = None; continue
        if not on:
            continue
        m = STEP_HEAD.match(l)
        if m:
            n = int(m.group(1))
            if n in out:
                probs.append(f"步号 {n} 重复")
            cur = out.setdefault(n, {"name": m.group(2)}); continue
        if TOP_ITEM.match(l):
            probs.append(f"一级编号项不是「N. **步名**」写法：{l[:40]}"); cur = None; continue
        m = re.match(r"^  - (输入|操作|输出|验证|时限)：(.*)$", l)
        if m and cur is not None:
            if m.group(1) in cur:
                probs.append(f"第 {[k for k, v in out.items() if v is cur][0]} 步「{m.group(1)}」栏重复")
            cur[m.group(1)] = m.group(2).strip()
    return out, probs


def split_top(text: str, sep: str):
    """按 sep 分项，〔〕和（）里的不分。"""
    parts, depth, buf = [], 0, ""
    for ch in text:
        if ch in "〔（(":
            depth += 1
        elif ch in "〕）)":
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append(buf); buf = ""
        else:
            buf += ch
    return parts + [buf]


def outputs(text: str):
    """输出栏 → [(产物名, 格式 ID 或 None)]：按「；」分项；项里「：」后是字段说明；按「、」分的每个名各带自己的〔格式 X〕。"""
    res = []
    for part in split_top(text.strip().rstrip("。"), "；"):
        part = split_top(part, "：")[0]
        for item in split_top(part, "、"):
            f = FMT.search(item)
            name = re.split(r"[〔（(]", item, maxsplit=1)[0].strip()
            if name:
                res.append((name, f.group(1) if f else None))
    return res


def protocol_errors(name: str, steps: dict, parsed: dict, defined: set):
    errs, seen = [], {}
    if not steps:
        return ["「## 步骤」里没有按 J1 写的步"]
    if sorted(steps) != list(range(1, len(steps) + 1)):
        errs.append(f"步号不连续：{sorted(steps)}")
    for n, st in sorted(steps.items()):
        for c in COLS:
            if not st.get(c):
                errs.append(f"第 {n} 步缺「{c}」栏")
        for prod, f in outputs(st.get("输出", "")):
            if prod in seen:
                errs.append(f"产物名「{prod}」在第 {seen[prod]}、{n} 步重名")
            seen.setdefault(prod, n)
            if f and f not in defined:
                errs.append(f"第 {n} 步输出「{prod}」引用的格式 {f} 不是现存规则 ID")
        inp = st.get("输入", "")
        if inp.count("〔") != inp.count("〕"):
            errs.append(f"第 {n} 步输入有没闭合的〔〕")
        for item in filter(None, (x.strip().rstrip("。") for x in split_top(inp, "；"))):
            if not [x for x in BRACKET.findall(item) if not x.startswith("格式 ")]:
                errs.append(f"第 {n} 步输入「{item[:30]}」没写来源（〔步N 名〕〔技能 步N 名〕或〔外部〕；〔格式 X〕不算来源）")
        for body in BRACKET.findall(inp):
            if body == "外部" or body.startswith("格式 "):
                continue
            m = REF_BODY.match(body)
            if not m:
                errs.append(f"第 {n} 步输入〔{body}〕：来源写法不对"); continue
            sk, k, prod = m.group(1) or name, int(m.group(2)), m.group(3).strip()
            src = parsed.get(sk)
            if src is None:
                errs.append(f"第 {n} 步输入〔{body}〕：技能 {sk} 不存在或没按 J1 写步骤"); continue
            if sk == name and k >= n:
                errs.append(f"第 {n} 步输入引用了本步或下游的第 {k} 步"); continue
            outs = dict(outputs(src.get(k, {}).get("输出", "")))
            if prod not in outs:
                errs.append(f"第 {n} 步输入〔{body}〕：{sk} 第 {k} 步输出里没有「{prod}」（有：{'、'.join(outs) or '无'}）")
            elif sk != name and not outs[prod]:
                errs.append(f"第 {n} 步输入〔{body}〕：跨技能交接的产物要在 {sk} 第 {k} 步输出写〔格式 X〕")
    return errs


def skill_ref_errors(md: str, pub: Path, priv: Path):
    """第 15 项：SKILL.md 反引号片段里的仓内路径与脚本参数。"""
    roots = {"$SAI": pub, "$PRIV": priv, "$E": pub / "global/engine/eval"}
    errs = []
    for span in re.findall(r"`([^`\n]+)`", md):
        scripts = []
        for var, root in roots.items():
            for m in re.finditer(re.escape(var) + r"/([^\s`'\"()<>…*$|;，。、]+)", span):
                rel = m.group(1).rstrip("/")
                if not (root / rel).exists():
                    errs.append(f"{var}/{rel} 不存在")
                elif rel.endswith(".py"):
                    scripts.append((root / rel).read_text(encoding="utf-8"))
        if scripts:
            for flag in sorted(set(re.findall(r"(?<![\w-])(--[a-z][\w-]*)", span))):
                if not any(f'"{flag}"' in src or f"'{flag}'" in src for src in scripts):
                    errs.append(f"「{span[:60]}」里的 {flag} 不在所调脚本里")
    return errs


def rule_map(qs):
    """规则与题的对应：规则 ID → 挂在它上面的非退役题号。"""
    hung = {}
    for f, q in qs:
        if q.get("status") != "退役":
            hung.setdefault(q.get("rule"), []).append(q.get("id"))
    return hung


def uncovered(defined, hung):
    return sorted(defined - set(hung), key=rid_key)


def ref_issues(texts, defined, retired, base):
    """第 4 项：页面正文里未定义的规则 ID；区间展开后含未定义或已退役的 ID。"""
    out = []
    for p, t in texts.items():
        body = TAGS.sub(" ", t)
        where = p.relative_to(base) if p.is_relative_to(base) else p
        bad = sorted(set(REF.findall(body)) - defined - retired, key=rid_key)
        if bad:
            out.append(f"4 引用了未定义的规则 ID：{where} {' '.join(bad)}")
        if PLAN_DIRS & set(p.parts):
            continue
        for m in RANGE.finditer(body):
            k, a, b = m.group(1), int(m.group(2)), int(m.group(3))
            if a >= b:
                continue
            miss = [f"{k}{n}" for n in range(a, b + 1) if f"{k}{n}" not in defined]
            if miss:
                out.append(f"4 区间引用含未定义或已退役的 ID：{where}「{m.group(0)}」含 {' '.join(miss)}")
    return out


def dangling(qs, defined, retired):
    """悬空：题挂的规则 ID 既不现存也未退役。"""
    return [(f, q) for f, q in qs if is_dangling(q, defined, retired)]


def git(repo: Path, *a):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, env=fp.git_env(repo))  # ㉘
    return r.stdout if r.returncode == 0 else None


def added_ids(repo: Path):
    """暂存区规则页比 HEAD 多出的 data-id。"""
    new = {}
    for name in filter(None, (git(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=AM", "--", "*.html") or "").split("\0")):
        now, _ = ids(git(repo, "show", f":{name}") or "")
        before, _ = ids(git(repo, "show", f"HEAD:{name}") or "")
        for i in now - before:
            new[i] = name
    return new


# 真跑题脚本核对项（skillrun.py 的 machine()）：kind → 必填字段；文本项交判分方
CHECK_KINDS = {"批准前未动": ("before",), "已代回": ("say",), "含": ("file", "text"), "新增行": ("file", "regex"),
               "导出一致": ("repo",), "提交": ("repo", "count"), "命令不含": ("regex",)}


def check_errors(x):
    if isinstance(x, str):
        return [] if x.strip() else ["文本项为空"]
    if not isinstance(x, dict):
        return ["须为文本或对象"]
    k = x.get("kind")
    if k not in CHECK_KINDS:
        return [f"kind 须为 {'／'.join(CHECK_KINDS)} 之一"]
    e = [] if isinstance(x.get("desc"), str) and x["desc"].strip() else ["desc 为空"]
    for f in CHECK_KINDS[k]:
        v = x.get(f)
        if f == "count":
            if not (isinstance(v, int) and v >= 0):
                e.append("count 须为非负整数")
        elif not (isinstance(v, str) and v.strip()):
            e.append(f"{f} 为空")
    if isinstance(x.get("file"), str) and not re.match(r"^(SAI|PRIV):[^/]", x["file"]):
        e.append("file 须为 SAI:路径 或 PRIV:路径")
    if x.get("repo") is not None and x.get("repo") not in ("SAI", "PRIV"):
        e.append("repo 须为 SAI 或 PRIV")
    for f in ("regex", "subject"):
        if isinstance(x.get(f), str):
            try:
                re.compile(x[f])
            except re.error as ex:
                e.append(f"{f} 不是合法正则：{ex}")
    return e


def fmt_errors(q):
    """题库格式加严（S13）：判据非空、input／history 类型对。"""
    e, s = [], lambda v: isinstance(v, str) and v.strip()
    for k in ("id", "source"):
        if k in q and not s(q[k]):
            e.append(f"{k} 为空或不是文本")
    inp, exp = q.get("input"), q.get("expect")
    skill = isinstance(inp, dict) and s(inp.get("skill"))
    if "rule" in q and not s(q["rule"]) and not (q["rule"] == "" and skill):
        e.append("rule 为空或不是文本（只测技能的题 rule 可为空字符串，此时 input.skill 必填）")
    typ, rv = q.get("type"), q.get("reverse")
    if rv is not None:
        if typ == "触发":
            e.append("触发题不做反跑，不写 reverse")
        elif not isinstance(rv, list) or not rv or not all(isinstance(x, str) and REV.fullmatch(x) for x in rv):
            e.append("reverse 须为非空列表，每项写 rule:规则ID 或 step:技能名:步号")
    if typ in ("触发", "真跑") and not skill:
        e.append(f"{typ}题 input.skill 必填")
    if not isinstance(inp, dict):
        e.append("input 不是对象")
    if not isinstance(exp, dict):
        e.append("expect 不是对象")
    elif typ == "触发":
        vals = [exp.get(k) for k in ("load", "start")]
        if any(k not in exp for k in ("load", "start")) or not all(v is None or isinstance(v, bool) for v in vals) \
                or not any(isinstance(v, bool) for v in vals):
            e.append("触发题 expect.load、expect.start 须为布尔或 null（null＝不判），至少一项是布尔")
        if isinstance(inp, dict) and not s(inp.get("user")):
            e.append("触发题 input.user 为空")
    elif q.get("type") == "机制":
        if not isinstance(exp.get("block"), bool):
            e.append("机制题 expect.block 不是布尔")
        if isinstance(inp, dict) and not s(inp.get("hook")):
            e.append("机制题 input.hook 为空")
    else:
        for k in ("pass", "fail"):
            if not s(exp.get(k)):
                e.append(f"expect.{k} 为空")
        if isinstance(inp, dict) and not isinstance(inp.get("user"), str):
            e.append(f"{typ}题 input.user 不是文本")
        if typ == "真跑":
            fx = q.get("fixture")
            if not isinstance(fx, dict):
                e.append("真跑题 fixture 不是对象")
            else:
                if not (isinstance(fx.get("files"), list) and fx["files"] and all(s(x) for x in fx["files"])):
                    e.append("真跑题 fixture.files 须为非空路径列表")
                if not (isinstance(fx.get("replies"), list) and all(isinstance(x, dict) and s(x.get("when")) and s(x.get("say")) for x in fx["replies"])):
                    e.append("真跑题 fixture.replies 须为列表，每项含非空 when、say")
                if not (isinstance(fx.get("checks"), list) and fx["checks"]):
                    e.append("真跑题 fixture.checks 须为非空列表")
                else:
                    e += [f"真跑题 fixture.checks 第 {i} 项：{m}" for i, x in enumerate(fx["checks"], 1) for m in check_errors(x)]
                if not (isinstance(fx.get("timeout"), int) and fx["timeout"] > 0):
                    e.append("真跑题 fixture.timeout 须为正整数（秒）")
    h = q.get("history")
    keys = [r[0] for r in REVIEW] or ["date", "change", "why"]
    if not isinstance(h, list) or not h or not all(isinstance(x, dict) and all(s(x.get(k)) for k in keys) for x in h):
        e.append(f"history 须为非空列表，每条含非空 {'、'.join(keys)}（《技能规格》J2 复核记录）")
    elif any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x.get("date"))) for x in h):
        e.append("history 的 date 须为 YYYY-MM-DD（《技能规格》J2 复核记录）")
    return e


REVIEW = []  # main() 从《技能规格》J2 的 data-schema="复核记录" 表读入


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="正在提交的仓库")
    ap.add_argument("--private", help="私有仓，缺省为公开仓同级的 SAI-private")
    ap.add_argument("--worktree", action="store_true", help="读两仓工作区，不读暂存区快照（手动排查用）")
    ap.add_argument("--refs", action="store_true", help="只跑第 4 项引用检查，有问题退出码 1")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    private = Path(a.private).resolve() if a.private else PUBLIC.parent / "SAI-private"
    if not (private / "personal").is_dir():
        sys.exit(f"找不到私有仓 {private}，规则检测拦截")
    block, note = [], []

    td = None
    if a.worktree:
        pub, priv = PUBLIC, private
        print("规则检测读：两仓工作区（--worktree）")
    else:
        td = tempfile.TemporaryDirectory(prefix="rulecheck-")
        try:
            pub, priv = fp.snapshot(Path(td.name), PUBLIC, private)
        except RuntimeError as e:
            sys.exit(f"规则检测拦截：{e}")
        print("规则检测读：两仓暂存区快照（git add 过的内容）")
    base = pub.parent

    defined, retired, texts = load_rules(pub, priv)
    REVIEW[:] = make.schema_table("复核记录", pub)
    if a.refs:
        issues = ref_issues(texts, defined, retired, base)
        for n in issues:
            print(n)
        print(f"引用检查：{len(issues)} 处")
        if td:
            td.cleanup()
        sys.exit(1 if issues else 0)
    rules = fp.Rules(pub, priv)
    for i, b in sorted(rules.body.items()):
        if len(b) > 1:
            block.append(f"11 规则重复定义：{i} 有 {len(b)} 处 data-id")
    for i in sorted(defined & retired, key=rid_key):
        block.append(f"11 规则既现役又退役：{i}")

    qs, seen = load_questions(pub, priv), {}
    for f, q in qs:
        where = f"{f.name} {q.get('id', '?')}"
        miss = [k for k in FIELDS if k not in q]
        if miss:
            block.append(f"5 题库格式：{where} 缺字段 {'、'.join(miss)}")
        for k, ok in ENUM.items():
            if k in q and q[k] not in ok:
                block.append(f"5 题库格式：{where} {k}={q[k]} 不在 {'／'.join(sorted(ok))}")
        for e in fmt_errors(q):
            block.append(f"5 题库格式：{where} {e}")
        if q.get("id") in seen:
            block.append(f"5 题库格式：题号 {q['id']} 重复（{seen[q['id']]}、{f.name}）")
        seen[q.get("id")] = f.name
        if is_dangling(q, defined, retired):
            block.append(f"1 悬空挂题：{where} 挂在 {q.get('rule')}，没有这条规则")
        elif q.get("status") != "退役" and q.get("rule") in retired - defined:
            block.append(f"12 现役题挂退役规则：{where} 挂在 {q.get('rule')}；题随之退役或改挂接替规则")
    hung = rule_map(qs)

    bank_rels = [(PUBLIC, "global/eval/题"), (private, "personal/eval/题")] + \
        [(private, d.relative_to(private).as_posix()) for d in sorted((private / "projects").glob("*/eval/题"))]
    for repo_, rel in bank_rels:  # 生效题内容改了须回草稿（S14）
        head = {}
        for name in filter(None, (git(repo_, "ls-tree", "--name-only", "-z", f"HEAD:{rel}") or "").split("\0")):
            try:
                head.update({q.get("id"): fp.qfp(q) for q in json.loads(git(repo_, "show", f"HEAD:{rel}/{name}") or "[]")})
            except ValueError:
                pass
        for f, q in qs:
            if q.get("status") == "生效" and q.get("id") in head and f.as_posix().endswith(f"{rel}/{f.name}") \
                    and (f.parent == (pub if repo_ == PUBLIC else priv) / rel) and head[q["id"]] != fp.qfp(q):
                block.append(f"13 改了生效题：{f.name} {q['id']} 内容与上次提交不同，须把 status 改回「草稿」并在 history 记一条（旧结论作废）")

    stale = list(fp.affected(rules, public=pub, private=priv))
    for f, q, d in stale:
        block.append(f"10 题指纹不符：{f.name} {q.get('id')} {'；'.join(d)}")
    if stale:
        block.append("10 处理：按现行规则逐题复核（要改的改题、history 加一条；不用改的 history 记「复核未改」），再运行 fp.py stamp --ids 题号，并 git add 题文件")

    for i, name in sorted(added_ids(repo).items()):
        if i not in hung:
            block.append(f"2 新规则没挂题：{i}（{name}）")

    sk = skills(pub, priv)
    sk_hung = {s for f, q in qs if q.get("status") != "退役" for s in fp.skills_of(q)}
    for f, q in qs:
        if q.get("status") == "退役":
            continue
        for s in fp.skills_of(q):
            if s not in sk:
                block.append(f"16 题挂不存在的技能：{f.name} {q.get('id')} input.skill={s}")
            elif sk[s]:
                block.append(f"16 现役题挂退役技能：{f.name} {q.get('id')} input.skill={s}；题随之退役或改挂")
    new_sk = {Path(n).parent.name for n in filter(None, (git(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=A", "--", "*skills/*/SKILL.md") or "").split("\0"))}
    for s in sorted(n for n in sk if not sk[n] and n not in sk_hung):
        if s in new_sk:
            block.append(f"14 新技能没挂题：{s}")
        else:
            note.append(f"14 技能未覆盖（没挂题）：{s}")
    for s in sorted(sk):
        for e in skill_ref_errors((fp.skill_dir(s, pub, priv) / "SKILL.md").read_text(encoding="utf-8"), pub, priv):
            block.append(f"15 技能 {s} 的 SKILL.md：{e}")
        for d in fp.skill_deps(s, pub):
            if not (pub / d).is_file():
                block.append(f"15 技能 {s} 的 sai-skill-deps：{d} 不存在")
            elif (pub / d).resolve().is_relative_to(fp.skill_dir(s, pub, priv).resolve()):
                block.append(f"15 技能 {s} 的 sai-skill-deps：{d} 在技能目录内，不用声明")

    bare = uncovered(defined, hung)
    if bare:
        note.append("3 未覆盖（没挂题）：" + " ".join(bare))

    note += ref_issues(texts, defined, retired, base)

    for bank in (pub / "global/eval/题", priv / "personal/eval/题", *sorted((priv / "projects").glob("*/eval/题"))):  # 两仓机制题都跑：钩子在公开仓，机制题在私有仓（S8）
        if any(q.get("type") == "机制" and q.get("status") != "退役" for f, q in qs if f.parent == bank):
            r = subprocess.run([sys.executable, "-I", str(HERE / "hooks.py"), "--bank", str(bank), "--check",
                                "--private", str(priv), "--hooks-root", str(pub / "global/engine")], capture_output=True, text=True)
            if r.returncode != 0:
                block.append(f"6 机制题不过（{bank.relative_to(base) if bank.is_relative_to(base) else bank}）：\n" + (r.stdout + r.stderr).strip())

    hooks_dir = pub / "global/engine/hooks"
    try:
        reg = {h["script"] for h in json.loads((hooks_dir / "user-hooks.json").read_text(encoding="utf-8"))["hooks"]}
        disk = {p.name for p in hooks_dir.glob("*.py")} - {"run.py", "codex_view.py"}
        for s in sorted(reg - disk):
            block.append(f"8 钩子登记有、目录无：{s}")
        for s in sorted(disk - reg):
            block.append(f"8 钩子目录有、登记无：{s}")
    except (OSError, ValueError, KeyError) as e:
        block.append(f"8 钩子登记表读不了：{e}")

    srcs = skill_sources(pub, priv)
    opted = {n for n, t in srcs.items() if "<li data-step" in t and not sk.get(n)}
    parsed, probs = {}, {}
    for n in opted:
        md = fp.skill_dir(n, pub, priv) / "SKILL.md"
        if md.is_file():
            parsed[n], probs[n] = parse_steps(md.read_text(encoding="utf-8"))
            src_n = len(re.findall(r"<li data-step\b", srcs[n]))
            if src_n != len(parsed[n]):
                probs[n].append(f"源 HTML 有 {src_n} 个 data-step，导出的 SKILL.md 认出 {len(parsed[n])} 步")
    for n in sorted(parsed):
        for e in probs[n] + protocol_errors(n, parsed[n], parsed, defined):
            block.append(f"18 技能 {n} 步骤协议：{e}")
    for n in sorted(x for x in sk if not sk[x] and x not in opted):
        (block if n in new_sk else note).append(f"18 技能 {n} 没按《技能规格》J1 写步骤协议（源 HTML 无 data-step）" + ("" if n in new_sk else "，存量整改归 ㊶"))

    st = subprocess.run([sys.executable, "-I", str(pub / "global/engine/make/make.py"), "selftest"], capture_output=True, text=True,
                        env=dict({k: v for k, v in os.environ.items() if k not in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE")},
                                 SAI_HOME=str(pub), SAI_PRIVATE=str(priv)))
    if st.returncode:
        block.append("19 提交检查自测不符（跑的是本次提交版本的 make.py 与 rulecheck）：\n" + (st.stdout + st.stderr).strip())
    if not a.worktree:
        for e in make.gate_errors(Path(a.repo), pub):
            block.append("17 落地闸门：" + e)

    budget = {"全局偏好": ([priv / "personal/docs/规格/偏好/全局偏好.md"], 8 * 1024),
              "宪章必读页": ([pub / "docs/规格/宪章/通用宪章.md", pub / "docs/规格/宪章/红线授权分工.md"], 4 * 1024)}
    for name, (files, limit) in budget.items():
        size = sum(f.stat().st_size for f in files if f.is_file())
        if size > limit:
            note.append(f"9 常驻预算超限：{name} {size}B＞{limit}B，细节压到下层、入口留指针")

    for n in note:
        print(n)
    for b in block:
        print("拦：" + b, file=sys.stderr)
    print(f"规则检测：规则 {len(defined)} 条、退役 {len(retired)} 条、题 {len(qs)} 道；拦 {len(block)} 处")
    if td:
        td.cleanup()
    sys.exit(1 if block else 0)


if __name__ == "__main__":
    main()
