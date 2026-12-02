"""规则存量整改工具。路径相对 --root，范围规则按顺序首次匹配。"""
import argparse
from collections import Counter, defaultdict
from fnmatch import fnmatchcase
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys

# 编号与 criteria.md 一一对应。命中仅用于召回。
RULES = {
    'H1': r'来源|原话|用户.{0,5}(?:说|回复|原句|提出)|当时说|据.{0,8}(?:反馈|意见)',
    'H2': r'20\d{2}[-年/]\d{1,2}(?:[-月/]\d{1,2})?|20\d{6}|当时|当天定|拍板|定于|决定|定下|定版',
    'H3': r'更正|原写|取代|替代|替换|改为|改成|原来|原先|原本|曾用|作废|废弃|淘汰|不再|撤销',
    'H4': r'旧|曾经|此前|以前|之前|过去|上轮|上一轮|上次|当初|早期|前身|教训|遗留|踩坑|迁[移入]|搬[自入]|沿用|拆自|首批|导入自|历史',
    'H5': r'已完成|已验证|已落地|已写好|已实现|试跑.{0,10}(?:通过|失败)|本轮|这次|本次|当场.{0,8}(?:过了|跑过)|复盘',
}
EFFECTIVE = re.compile(r'自\s*(?:20\d{2}[-年/]\d{1,2}(?:[-月/]\d{1,2}日?)?|20\d{6}|〈时点〉)\s*起')


class Body(HTMLParser):
    """以块元素为单位，保留内联文本。按标题定位紧随其后的修改规则表。"""
    blocks = set('p li tr h1 h2 h3 h4 h5 h6 blockquote pre dt dd div section article ul ol table body main button'.split())

    def __init__(self):
        super().__init__()
        self.active = self.hidden = self.table_depth = 0
        self.pending = False
        self.parts = []
        self.items = []
        self.skipped = 0

    def flush(self):
        if self.parts:
            line = self.parts[0][0]
            value = re.sub(r'\s+', ' ', ''.join(t for _, t in self.parts)).strip()
            if value:
                self.items.append((line, value))
            self.parts.clear()

    def handle_starttag(self, tag, attrs):
        if tag == 'body':
            self.active = 1
        if tag in ('style','script'):
            self.hidden += 1
        if tag in self.blocks:
            self.flush()
        if tag == 'table' and (self.pending or self.table_depth):
            self.table_depth += 1
            self.skipped += 1
            self.pending = False
        if tag in ('td','th','br') and self.parts:
            self.parts.append((self.getpos()[0], ' '))

    def handle_endtag(self, tag):
        if tag in self.blocks:
            self.flush()
        if re.fullmatch(r'h[1-6]',tag):
            self.pending = bool(self.items and self.items[-1][1].strip() == '修改规则表')
        if tag == 'table' and self.table_depth:
            self.table_depth -= 1
        if tag in ('style','script'):
            self.hidden -= 1
        if tag == 'body':
            self.active = 0

    def handle_data(self, data):
        if self.active and not self.hidden and not self.table_depth and (data.strip() or self.parts):
            self.parts.append((self.getpos()[0] + data[:len(data)-len(data.lstrip())].count('\n'),data))

PATTERNS = [
    ("来源：", re.compile(r"来源[:：]")),
    ("用户＋日期＋定／指出", re.compile(r"用户\s*20\d{2}-\d{1,2}-\d{1,2}\s*(?:定|指出)")),
    ("更正：原写", re.compile(r"更正[:：]\s*原写")),
]
GUARD_EFFECTIVE = re.compile(r"自\s*(?:20\d{2}[-年/]\d{1,2}(?:[-月/]\d{1,2}日?)?|〈时点〉)\s*起")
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


def guard(a):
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
                    t = GUARD_EFFECTIVE.sub("", html.unescape(re.sub(r"<[^>]+>", "", l[1:])))
                    for name, p in PATTERNS:
                        mm = p.search(t)
                        if mm:
                            hits.append(f"  {f}:{ln} 出现「{mm.group(0)}」（{name}）")
                            break
                ln += 1
    if hits:
        mode = "拦截" if a.mode == "block" else "提示，不拦"
        print(f"F5 历史检查（{mode}）：方案页正文不写来源与决定日期，来源请记进修改规则表", file=sys.stderr)
        print("\n".join(hits), file=sys.stderr)
    return int(bool(hits) and a.mode == "block")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def rows(path, key):
    if Path(path).suffix == ".jsonl":
        return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    data = read(path)
    return data[key] if isinstance(data, dict) else data


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(a, result, inputs, done=True):
    result.update(inputs={str(p): digest(Path(p).read_bytes()) for p in inputs},
                  tool=f"retrofit/1 {a.command}", done=done)
    Path(a.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


def inventory(a):
    config = read(a.scope)
    files = []
    names = set()
    for repo in sorted(map(Path.resolve, a.repo), key=lambda p: p.name):
        if not repo.is_dir() or repo.name in names:
            raise ValueError(f"仓目录无效或重名：{repo}")
        names.add(repo.name)
        paths = []
        def fail(error):
            raise error
        for base, dirs, entries in os.walk(repo, onerror=fail):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in entries:
                p = Path(base, name)
                if name == "LICENSE" or p.suffix.lower() in {".html", ".md", ".txt"}:
                    if not p.is_symlink() and p.is_file():
                        paths.append(p.relative_to(repo).as_posix())
        for path in sorted(paths):
            file = f"{repo.name}/{path}"
            rule = next((r for r in config["rules"] if fnmatchcase(file, r["pattern"])), {})
            if rule.get("status") not in ("在范围", "排除") or not str(rule.get("reason") or "").strip():
                raise ValueError(f"缺少范围或理由：{file}")
            raw = (repo/path).read_bytes()
            files.append(dict(repo=repo.name, file=file, lines=raw.count(b"\n"),
                              fingerprint=digest(raw), status=rule["status"], reason=rule["reason"]))
    write(a, dict(files=files, lines=sum(f["lines"] for f in files),
                  approved=config.get("approved", False)), [a.scope])


def scan(a):
    hits, blocks, stats = [], [], {}
    paths = [r["file"] for r in read(a.scope)["files"] if r["status"] == "在范围"]
    for path in paths:
        page = Body()
        page.feed((a.root/path).read_text())
        page.close()
        unmatched = 0
        for line, value in page.items:
            words = EFFECTIVE.sub(" ", value)
            matches = {k: list(dict.fromkeys(re.findall(p, words))) for k, p in RULES.items()}
            record = dict(file=path, line=line, text=value, fingerprint=digest(value.encode()))
            blocks.append(record)
            if any(matches.values()):
                hits.append(dict(id=f"C{len(hits)+1:03}", **record,
                                 matches={k:v for k,v in matches.items() if v}))
            else:
                unmatched += 1
        stats[path] = dict(units=len(page.items), unmatched=unmatched, excluded_tables=page.skipped)
    write(a, dict(files=stats, candidates=hits, blocks=blocks), [a.scope, *(a.root/p for p in paths)])


def sample(a):
    if a.per_file < 0:
        raise ValueError("每层抽样数须非负")
    def key(row):
        return row["file"], row["line"], row["text"]
    excluded = Counter(map(key, rows(a.candidates, "candidates")))
    groups = defaultdict(list)
    for row in rows(a.blocks, "blocks"):
        group = groups[row["file"]]
        if excluded[key(row)]:
            excluded[key(row)] -= 1
        else:
            group.append(row)
    if any(excluded.values()):
        raise ValueError("候选与块全集不符")
    rng = random.Random(a.seed)
    samples = [dict(row, judgment=None) for path in groups
               for row in rng.sample(groups[path], min(a.per_file, len(groups[path])))]
    write(a, dict(population=sum(map(len, groups.values())), strata={p:len(g) for p,g in groups.items()},
                  method="按文件分层、层内无放回", per_file=a.per_file, seed=a.seed,
                  samples=samples, missed=None, limitations="仅覆盖抽中块"), [a.blocks, a.candidates])


def unique(records):
    result = {}
    for row in records:
        if not row["id"] or row["id"] in result:
            raise ValueError(f"空或重复编号：{row['id']}")
        result[row["id"]] = row
    return result


class TargetTable(HTMLParser):
    """定位锚点处或紧随锚点的首张表，按单元格核对整行。"""
    def __init__(self, anchor):
        super().__init__()
        self.anchor = anchor
        self.ready = self.active = self.finished = False
        self.rows = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if self.finished:
            return
        if dict(attrs).get("id") == self.anchor:
            self.ready = True
        if self.ready and tag == "table":
            self.active = True
        if self.active and tag == "tr":
            self.rows.append([])
        if self.active and tag in ("td", "th"):
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if self.active and tag in ("td", "th") and self.cell is not None:
            self.rows[-1].append("".join(self.cell).strip())
            self.cell = None
        if self.active and tag == "table":
            self.finished = True
            self.active = False


def verify(a):
    before = unique(rows(a.before, "candidates"))
    after = unique(rows(a.after, "candidates"))
    applied = unique(rows(a.applied, "applied"))
    decisions = {r["id"]: r for r in rows(a.decisions, "decisions") if r["kind"] == "终判"}
    errors = sorted((decisions.keys() | applied.keys()) - before.keys())
    # 原位不动的终判：保留、转 rule-change（转办）、歧义（挂起，待用户裁定）
    inplace = ("保留", "转 rule-change", "歧义")
    counts = dict.fromkeys(("删", "移", "改写") + inplace, 0)
    expected = defaultdict(list)
    moves = []
    inputs = [a.before, a.after, a.decisions, a.applied]
    for id_, row in before.items():
        decision = decisions.get(id_, {})
        action = decision.get("action")
        if action not in counts or (action not in inplace and id_ not in applied):
            errors.append(id_)
            continue
        if action not in inplace:
            evidence = applied[id_]
            final_text = decision.get("after", "")
            if (evidence.get("before_fingerprint") != digest(row["text"].encode())
                    or evidence.get("after_fingerprint") != digest(final_text.encode())
                    or not evidence.get("commit")):
                errors.append(id_)
                continue
        counts[action] += 1
        text = row["text"] if action in inplace else decision.get("after")
        if action != "删" and text:
            expected[row["file"], text].append(id_)
        if action == "移":
            path, _, anchor = decision["target"].partition("#")
            target = a.root/path
            table = TargetTable(anchor)
            if target.is_file():
                inputs.append(target)
                table.feed(target.read_text())
                table.close()
            cells = [decision["table_row"][k] for k in ("规则", "改什么", "来源", "状态")]
            moves.append(dict(id=id_, target=decision["target"], matched=cells in table.rows))
    residuals = []
    for row in after.values():
        ids = expected[row["file"], row["text"]]
        residuals.append(dict(file=row["file"], line=row["line"], text=row["text"],
                              before_id=ids.pop(0) if ids else None))
    diff = len(before) - sum(counts.values())
    missing_kept = [i for ids in expected.values() for i in ids if decisions[i]["action"] in inplace]
    ok = not (errors or diff or missing_kept or any(not m["matched"] for m in moves)
              or any(r["before_id"] is None for r in residuals))
    status = ("部分完成" if counts["歧义"] else "完成") if ok else "不通过"
    write(a, dict(total=len(before), status=status, counts=counts, difference=diff, invalid_ids=errors,
                  missing_kept=missing_kept, residuals=residuals, moves=moves,
                  pre_commit="NOT_TESTED"), inputs, ok)
    return int(not ok)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for run, output in [(inventory,"scope.json"), (scan,"scan.json"), (sample,"recall.json"),
                        (verify,"verify.json"), (guard,None)]:
        p = subs.add_parser(run.__name__)
        p.set_defaults(run=run)
        if output:
            p.add_argument("--output", default=output, help="产物路径")
        if run in (scan, guard):
            p.add_argument("--profile", choices=["f5"], required=True)
        if run in (scan, verify):
            p.add_argument("--root", type=Path, default=Path("."), help="仓目录的共同父目录")
        if run in (inventory, scan):
            p.add_argument("--scope", required=True, help="范围规则文件或盘点产物")
        if run == inventory:
            p.add_argument("--repo", type=Path, action="append", required=True, help="仓目录，可重复")
        if run == guard:
            p.add_argument("--mode", choices=["warn", "block"], required=True)
            p.add_argument("--repo", default=".")
        if run == sample:
            for arg in ("blocks", "candidates"):
                p.add_argument("--"+arg, required=True)
            p.add_argument("--seed", type=int, required=True)
            p.add_argument("--per-file", type=int, required=True)
        if run == verify:
            for arg in ("before", "after", "decisions", "applied"):
                p.add_argument("--"+arg, required=True)
    args = parser.parse_args()
    try:
        return args.run(args)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f"输入或读写错误：{error}\n")


if __name__ == "__main__":
    sys.exit(main())
