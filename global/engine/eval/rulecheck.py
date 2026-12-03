"""改规则当场验证的脚本检测（《通用层搭建》eval 落地策略《原理与落地使用方案》「两道检查」的当场验证）。

用法：python3 -I global/engine/eval/rulecheck.py --repo <正在提交的仓库>
两仓都读：公开仓（本脚本所在仓）docs/ 与 global/eval/题，私有仓 personal/docs/ 与 personal/eval/题。
缺省读两仓暂存区快照（fp.snapshot：本仓与另一仓都取 git add 过的内容），检测的就是将要提交的内容（S12）；--worktree 改读工作区。
  拦  1 题库每道题的 rule 指向现存或退役的规则 ID
  拦  2 本次提交新增的规则 ID（暂存区比 HEAD 多出的 data-id）至少挂一道题
  列  3 没挂题的规则（未覆盖）
  列  4 页面正文引用了未定义的规则 ID
  拦  5 题库格式：必填字段、题号不重复、取值合法、判据非空、input／history 类型（S13）
  拦  6 两仓题库里的机制题全过（调 hooks.py --check，钩子取快照里的公开仓）（S8）
  拦  8 钩子登记对账：global/engine/hooks/user-hooks.json 登记的脚本都在目录里；目录里的钩子脚本（除 run.py、codex_view.py）都已登记
  拦 11 规则重复定义（同一 ID 多处 data-id）、既现役又退役（S6）
  拦 12 现役题挂在退役规则上（S5）
  拦 13 生效题内容（去掉 basis、status、history）与 HEAD 不同却仍是「生效」（S14）
  拦 10 题的 basis 与当前指纹一致（fp.py）：规则、所引规则、技能、钩子改了，挂着的题要先复核、再 stamp；没有 basis 也拦
  列  9 常驻预算：本机启动常驻读入的全局偏好 ≤ 8KB、宪章必读页（通用宪章、红线授权分工）合计 ≤ 4KB，超了只报不拦
导出一致由 export_md.py --check 负责，这里不重复。
规则 ID 定义：元素上的 data-id；退役编号：元素上的 data-retired（空格分隔）。
"""
import argparse, json, os, re, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # -I 模式不自动加脚本目录
import fp  # noqa: E402
PUBLIC = HERE.parents[2]
ID = r"[GFPKT][0-9]+"
DEF = re.compile(rf'data-id="({ID})"')
RET = re.compile(r'data-retired="([^"]*)"')
REF = re.compile(rf"(?<![A-Za-z0-9_-])({ID})(?![A-Za-z0-9_])")
TAGS = re.compile(r"<(style|script)\b.*?</\1>|<[^>]+>", re.S)
FIELDS = ("id", "rule", "layer", "type", "source", "input", "expect", "author", "status", "history")
ENUM = {"layer": {"通用", "个人", "项目"}, "type": {"机制", "行为"}, "author": {"Claude", "Codex"}, "status": {"草稿", "生效", "退役"}}


def pages(public: Path, private: Path):
    yield from sorted((public / "docs").rglob("*.html"))
    yield from (p for p in sorted((private / "personal/docs").rglob("*.html")) if "交接" not in p.parts)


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
    for root in (public / "global/eval/题", private / "personal/eval/题"):
        for f in sorted(root.glob("*.json")):
            for q in json.loads(f.read_text(encoding="utf-8")):
                yield f, q


def load_questions(public: Path, private: Path):
    return list(banks(public, private))


def is_dangling(q, defined, retired):
    return q.get("rule") not in defined | retired


def rule_map(qs):
    """规则与题的对应：规则 ID → 挂在它上面的非退役题号。"""
    hung = {}
    for f, q in qs:
        if q.get("status") != "退役":
            hung.setdefault(q.get("rule"), []).append(q.get("id"))
    return hung


def uncovered(defined, hung):
    return sorted(defined - set(hung), key=rid_key)


def dangling(qs, defined, retired):
    """悬空：题挂的规则 ID 既不现存也未退役。"""
    return [(f, q) for f, q in qs if is_dangling(q, defined, retired)]


def git(repo: Path, *a):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)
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


def fmt_errors(q):
    """题库格式加严（S13）：判据非空、input／history 类型对。"""
    e, s = [], lambda v: isinstance(v, str) and v.strip()
    for k in ("id", "rule", "source"):
        if k in q and not s(q[k]):
            e.append(f"{k} 为空或不是文本")
    inp, exp = q.get("input"), q.get("expect")
    if not isinstance(inp, dict):
        e.append("input 不是对象")
    if not isinstance(exp, dict):
        e.append("expect 不是对象")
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
            e.append("行为题 input.user 不是文本")
    h = q.get("history")
    if not isinstance(h, list) or not h or not all(isinstance(x, dict) and all(s(x.get(k)) for k in ("date", "change", "why")) for x in h):
        e.append("history 须为非空列表，每条含非空 date、change、why")
    return e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="正在提交的仓库")
    ap.add_argument("--private", help="私有仓，缺省为公开仓同级的 SAI-private")
    ap.add_argument("--worktree", action="store_true", help="读两仓工作区，不读暂存区快照（手动排查用）")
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

    for repo_, rel in ((PUBLIC, "global/eval/题"), (private, "personal/eval/题")):  # 生效题内容改了须回草稿（S14）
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

    bare = uncovered(defined, hung)
    if bare:
        note.append("3 未覆盖（没挂题）：" + " ".join(bare))

    for p, t in texts.items():
        body = TAGS.sub(" ", t)
        bad = sorted(set(REF.findall(body)) - defined - retired)
        if bad:
            note.append(f"4 引用了未定义的规则 ID：{p.relative_to(base) if p.is_relative_to(base) else p} {' '.join(bad)}")

    for bank in (pub / "global/eval/题", priv / "personal/eval/题"):  # 两仓机制题都跑：钩子在公开仓，机制题在私有仓（S8）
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
