"""改规则当场验证的脚本检测（《通用层搭建》eval 落地策略《原理与落地使用方案》「两道检查」的当场验证）。

用法：python3 -I global/engine/eval/rulecheck.py --repo <正在提交的仓库>
两仓都读：公开仓（本脚本所在仓）docs/ 与 global/eval/题，私有仓 personal/docs/ 与 personal/eval/题。
  拦  1 题库每道题的 rule 指向现存或退役的规则 ID
  拦  2 本次提交新增的规则 ID（暂存区比 HEAD 多出的 data-id）至少挂一道题
  列  3 没挂题的规则（未覆盖）
  列  4 页面正文引用了未定义的规则 ID
  拦  5 题库格式：必填字段、题号不重复、取值合法
  拦  6 正在提交的仓库题库里的机制题全过（调 hooks.py --check）
  拦  7 旧规则仓副本与真源逐字一致：~/agent-rules/charter/全局偏好.md 里以「- **P<n> 」开头的行，须与私有仓导出 md 同号行相同（⑤ 删副本时删本项；旧仓不在则跳过）
  拦  8 钩子登记对账：global/engine/hooks/user-hooks.json 登记的脚本都在目录里；目录里的钩子脚本（除 run.py、codex_view.py）都已登记
  列  9 常驻预算：本机启动常驻读入的全局偏好 ≤ 8KB、宪章必读页（通用宪章、红线授权分工）合计 ≤ 4KB，超了只报不拦
导出一致由 export_md.py --check 负责，这里不重复。
规则 ID 定义：元素上的 data-id；退役编号：元素上的 data-retired（空格分隔）。
"""
import argparse, json, os, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="正在提交的仓库")
    ap.add_argument("--private", help="私有仓，缺省为公开仓同级的 SAI-private")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    private = Path(a.private).resolve() if a.private else PUBLIC.parent / "SAI-private"
    if not (private / "personal").is_dir():
        sys.exit(f"找不到私有仓 {private}，规则检测拦截")
    block, note = [], []

    defined, retired, texts = load_rules(PUBLIC, private)

    qs, seen = load_questions(PUBLIC, private), {}
    for f, q in qs:
        where = f"{f.name} {q.get('id', '?')}"
        miss = [k for k in FIELDS if k not in q]
        if miss:
            block.append(f"5 题库格式：{where} 缺字段 {'、'.join(miss)}")
        for k, ok in ENUM.items():
            if k in q and q[k] not in ok:
                block.append(f"5 题库格式：{where} {k}={q[k]} 不在 {'／'.join(sorted(ok))}")
        if q.get("id") in seen:
            block.append(f"5 题库格式：题号 {q['id']} 重复（{seen[q['id']]}、{f.name}）")
        seen[q.get("id")] = f.name
        if is_dangling(q, defined, retired):
            block.append(f"1 悬空挂题：{where} 挂在 {q.get('rule')}，没有这条规则")
    hung = rule_map(qs)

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
            note.append(f"4 引用了未定义的规则 ID：{p.relative_to(PUBLIC.parent) if p.is_relative_to(PUBLIC.parent) else p} {' '.join(bad)}")

    bank = repo / ("global/eval/题" if repo == PUBLIC else "personal/eval/题")
    if any(q.get("type") == "机制" and q.get("status") != "退役" for f, q in qs if f.parent == bank):
        r = subprocess.run([sys.executable, "-I", str(HERE / "hooks.py"), "--bank", str(bank), "--check",
                            "--private", str(private)], capture_output=True, text=True)
        if r.returncode != 0:
            block.append("6 机制题不过：\n" + (r.stdout + r.stderr).strip())

    old = Path(os.environ.get("AGENT_RULES") or Path.home() / "agent-rules") / "charter/全局偏好.md"
    truth = private / "personal/docs/规格/偏好/全局偏好.md"
    if old.is_file() and truth.is_file():
        pid = re.compile(r"^- \*\*(P[0-9]+) ")
        src = {m.group(1): l for l in truth.read_text(encoding="utf-8").splitlines() if (m := pid.match(l))}
        for l in old.read_text(encoding="utf-8").splitlines():
            m = pid.match(l)
            if m and src.get(m.group(1)) != l:
                block.append(f"7 旧规则仓副本与真源不一致：{m.group(1)}（改真源后重新复制到 {old}）")

    hooks_dir = PUBLIC / "global/engine/hooks"
    try:
        reg = {h["script"] for h in json.loads((hooks_dir / "user-hooks.json").read_text(encoding="utf-8"))["hooks"]}
        disk = {p.name for p in hooks_dir.glob("*.py")} - {"run.py", "codex_view.py"}
        for s in sorted(reg - disk):
            block.append(f"8 钩子登记有、目录无：{s}")
        for s in sorted(disk - reg):
            block.append(f"8 钩子目录有、登记无：{s}")
    except (OSError, ValueError, KeyError) as e:
        block.append(f"8 钩子登记表读不了：{e}")

    budget = {"全局偏好": ([private / "personal/docs/规格/偏好/全局偏好.md"], 8 * 1024),
              "宪章必读页": ([PUBLIC / "docs/规格/宪章/通用宪章.md", PUBLIC / "docs/规格/宪章/红线授权分工.md"], 4 * 1024)}
    for name, (files, limit) in budget.items():
        size = sum(f.stat().st_size for f in files if f.is_file())
        if size > limit:
            note.append(f"9 常驻预算超限：{name} {size}B＞{limit}B，细节压到下层、入口留指针")

    for n in note:
        print(n)
    for b in block:
        print("拦：" + b, file=sys.stderr)
    print(f"规则检测：规则 {len(defined)} 条、退役 {len(retired)} 条、题 {len(qs)} 道；拦 {len(block)} 处")
    sys.exit(1 if block else 0)


if __name__ == "__main__":
    main()
