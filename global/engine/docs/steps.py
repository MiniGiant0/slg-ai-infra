"""步骤列表按依赖排序（step-order 技能）。

用法：python3 -I global/engine/docs/steps.py <方案页.html> [--check]
对页内每个带 data-step 条目的 <ol class="steps">：
  data-step   步骤编号，固定当 ID，不随排序改变；新步骤接着最大号往后编
  data-pre    前置步骤编号，空格分隔；没有就不写
  data-merged 已并入的步骤编号；并入的步骤排在最后
排序：前置都排完才能排；同时可排的，按 完成 → 进行中 → 待开始 → 暂停，再按解锁的下游步骤数从多到少（已完成的不比），再按编号。
状态读 li 的 class（st-done／st-doing／st-todo）；待开始且标签写「暂停」的算暂停。
显示：每个 li 写 style="counter-set:st N"，圆圈里显示编号而不是位置；md 导出按 data-step 编号。
--check：只检查顺序与显示是否已是排序结果，不写文件；不一致退出码 1。
前置写了不存在的编号、有环、编号重复、缺 data-step、正文「前置：」与 data-pre 不一致：报错退出码 2，不改文件。
"""
import argparse, re, sys
from pathlib import Path

OL = re.compile(r'(<ol class="steps">)(.*?)(</ol>)', re.S)
LI = re.compile(r'<li\b[^>]*>.*?</li>', re.S)
ATTR = lambda name: re.compile(rf'\s{name}="([^"]*)"')
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳" + "".join(map(chr, range(0x3251, 0x3260))) + "".join(map(chr, range(0x32B1, 0x32C0)))  # ①～㊿
RANK = {"st-done": 0, "st-doing": 1, "st-todo": 2}


class StepError(Exception):
    pass


def parse(li):
    step = ATTR("data-step").search(li)
    if not step:
        raise StepError(f"缺 data-step：{re.sub('<[^>]+>', '', li)[:40]}")
    cls = ATTR("class").search(li)
    rank = RANK.get(cls.group(1) if cls else "", 2)
    if rank == 2 and re.search(r"<strong>暂停", li):
        rank = 3
    pre = ATTR("data-pre").search(li)
    merged = ATTR("data-merged").search(li)
    pres = [int(x) for x in pre.group(1).split()] if pre else []
    said = re.search(r"前置：([^。<]*)", re.sub(r"<(?!strong)[^>]+>", "", li))
    said = [CIRCLED.index(c) + 1 for c in said.group(1) if c in CIRCLED] if said else []
    if sorted(said) != sorted(pres):
        raise StepError(f"步骤 {step.group(1)} 正文「前置：」与 data-pre 不一致：{said} ≠ {pres}")
    return {"n": int(step.group(1)), "pre": pres,
            "merged": bool(merged), "rank": rank, "html": li}


def order(steps):
    by = {s["n"]: s for s in steps}
    if len(by) != len(steps):
        raise StepError("data-step 编号重复")
    for s in steps:
        bad = [p for p in s["pre"] if p not in by]
        if bad:
            raise StepError(f"步骤 {s['n']} 的前置不存在：{bad}")
    down = {n: set() for n in by}  # 每步的全部下游

    def collect(n, seen):
        for s in steps:
            if n in s["pre"] and s["n"] not in seen:
                seen.add(s["n"]); collect(s["n"], seen)
        return seen
    for n in by:
        down[n] = collect(n, set())
    live = [s for s in steps if not s["merged"]]
    done, out = set(), []
    while len(out) < len(live):
        ready = [s for s in live if s["n"] not in done and all(p in done or by[p]["merged"] for p in s["pre"])]
        if not ready:
            raise StepError("前置有环：" + " ".join(str(s["n"]) for s in live if s["n"] not in done))
        s = min(ready, key=lambda s: (s["rank"], 0 if s["rank"] == 0 else -len(down[s["n"]]), s["n"]))
        out.append(s); done.add(s["n"])
    return out + sorted((s for s in steps if s["merged"]), key=lambda s: s["n"])


def show(s):
    li = re.sub(r'\sstyle="counter-set:st \d+"', "", s["html"])
    return li.replace("<li", f'<li style="counter-set:st {s["n"]}"', 1)


def rewrite(text):
    def one(m):
        lis = LI.findall(m.group(2))
        if not lis or "data-step" not in lis[0]:
            return m.group(0)
        steps = [parse(li) for li in lis]
        return m.group(1) + "\n" + "\n".join(show(s) for s in order(steps)) + "\n" + m.group(3)
    return OL.sub(one, text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("page")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    p = Path(a.page)
    text = p.read_text(encoding="utf-8")
    try:
        new = rewrite(text)
    except StepError as e:
        print(f"步骤排序：{p}：{e}", file=sys.stderr)
        sys.exit(2)
    if new == text:
        print(f"步骤排序：{p} 已按依赖排好")
        return
    if a.check:
        print(f"步骤排序：{p} 顺序与依赖不符，运行 steps.py 重排", file=sys.stderr)
        sys.exit(1)
    p.write_text(new, encoding="utf-8")
    print(f"步骤排序：{p} 已重排")


if __name__ == "__main__":
    main()
