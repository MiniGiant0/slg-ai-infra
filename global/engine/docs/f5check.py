"""F5 历史检查（宪章《方案页》F5，提示模式）：查本次提交在 设计/ 下 HTML 里新增的行，
出现明确的历史写法就打印提醒。只提示不拦，退出码恒为 0。
用法：python3 -I global/engine/docs/f5check.py --repo <仓库>
不查：修改规则表（来源本该记在那里）、「自〈时点〉起」生效时点、本次未改动的行。
"""
import argparse, html, re, subprocess, sys

PATTERNS = [
    ("来源：", re.compile(r"来源[:：]")),
    ("用户＋日期＋定／指出", re.compile(r"用户\s*20\d{2}-\d{1,2}-\d{1,2}\s*(?:定|指出)")),
    ("更正：原写", re.compile(r"更正[:：]\s*原写")),
]
EFFECTIVE = re.compile(r"自\s*(?:20\d{2}[-年/]\d{1,2}(?:[-月/]\d{1,2}日?)?|〈时点〉)\s*起")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def git(repo, *args):
    return subprocess.run(["git", "-c", "core.quotepath=false", "-C", repo, *args], capture_output=True, text=True).stdout


def table_ranges(text):
    """修改规则表所在行号区间：从「修改规则表」标题到其后第一个 </table>。"""
    lines, out, start = text.split("\n"), [], None
    for i, l in enumerate(lines, 1):
        if start is None and re.search(r"<h[23][^>]*>\s*修改规则表", l):
            start = i
        elif start is not None and "</table>" in l:
            out.append((start, i)); start = None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()
    files = [f for f in git(a.repo, "diff", "--cached", "--name-only", "--diff-filter=AM").splitlines()
             if f.endswith(".html") and "设计/" in f]
    hits = []
    for f in files:
        ranges = table_ranges(git(a.repo, "show", f":{f}"))
        ln = 0
        for l in git(a.repo, "diff", "--cached", "-U0", "--", f).splitlines():
            m = HUNK.match(l)
            if m:
                ln = int(m.group(1)); continue
            if l.startswith("+") and not l.startswith("+++"):
                if not any(s <= ln <= e for s, e in ranges):
                    t = EFFECTIVE.sub("", html.unescape(re.sub(r"<[^>]+>", "", l[1:])))
                    for name, p in PATTERNS:
                        mm = p.search(t)
                        if mm:
                            hits.append(f"  {f}:{ln} 出现「{mm.group(0)}」（{name}）")
                            break
                ln += 1
    if hits:
        print("F5 历史检查（提示，不拦）：方案页正文不写来源与决定日期，来源请记进修改规则表", file=sys.stderr)
        print("\n".join(hits), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
