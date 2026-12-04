#!/usr/bin/env python3
"""对策库：执行生成的 JSON，个人层 personal/对策/对策.json，项目层 projects/<项目>/对策/对策.json。

规则源：docs/设计/规则方案页/错误闭环方案.html 第三节「对策库」；必填元数据依《知识与记忆》T1（场景、最后确认日期、重要性）。
来源错误项不存这里：由台账里错误项的 countermeasure 反查（一事实一处）；复发次数同样由台账派生。
每次写入后自动重出对策展示页（measures_view.py）。

用法：
  measures.py add --desc "防什么错、怎么防" --rule P12 [--rule ...] --scene 每条回复 [--scene ...] \
      [--importance 高|中|低] [--acceptance 机器|人眼] [--project 项目] --task 通用层搭建㉝
  measures.py set C-1 [--mechanism 闸门] [--acceptance 机器|人眼] [--gate 仓:路径] [--question 题号] [--checklist 仓:路径] [--status 已落地] [--confirm]
  measures.py retire C-2 --note 原因 [--replaced-by C-1 --approval "用户确认原话"]   # 合一须用户确认
  measures.py list
"""
import argparse, fcntl, json, re, sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record import PRIVATE, TZ  # noqa: E402

MECHS = ["待定", "闸门", "固定格式+闸门", "行为题", "检查清单"]
STATUSES = ["待定机制", "执行中", "已落地", "退役"]
IMPORTANCE = ["高", "中", "低"]
ACCEPTANCE = ["机器", "人眼"]  # 验收方式，缺省机器；人眼的在机器部分全过后交用户（错误闭环方案第三节）
FIELDS = ("id", "layer", "desc", "rules", "scenes", "importance", "confirmed_at", "mechanism",
          "artifacts", "status", "task")


def files():
    yield PRIVATE / "personal/对策/对策.json", "个人"
    for d in sorted((PRIVATE / "projects").glob("*")):
        if d.is_dir():
            yield d / "对策/对策.json", f"项目:{d.name}"


def load_all():
    out = []
    for f, layer in files():
        if f.exists():
            for m in json.loads(f.read_text(encoding="utf-8") or "[]"):
                out.append((f, layer, m))
    return out


def find(cid):
    for f, layer, m in load_all():
        if m["id"] == cid:
            return f, m
    raise SystemExit(f"找不到对策 {cid}")


@contextmanager
def locked():
    """发号与写入串行：锁文件放私有仓 .git 目录里，不会被提交。"""
    with open(PRIVATE / ".git/对策.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def write(f, ms):
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(ms, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(f)


def rerender():
    from measures_view import render
    print(f"对策展示页已更新 {render()}")


def today():
    return datetime.now(TZ).strftime("%Y-%m-%d")


def check():
    """自检：字段齐全、取值合法、编号唯一、目录与层一致。返回问题列表。"""
    bad, seen = [], set()
    for f, layer, m in load_all():
        miss = [k for k in FIELDS if k not in m]
        if miss: bad.append(f"{m.get('id')} 缺 {miss}")
        if m.get("id") in seen: bad.append(f"{m['id']} 编号重复")
        seen.add(m.get("id"))
        if m.get("layer") != layer: bad.append(f"{m.get('id')} 层「{m.get('layer')}」与目录「{layer}」不符")
        if m.get("mechanism") not in MECHS: bad.append(f"{m.get('id')} 机制非法")
        if m.get("status") not in STATUSES: bad.append(f"{m.get('id')} 状态非法")
        if m.get("importance") not in IMPORTANCE: bad.append(f"{m.get('id')} 重要性非法")
        if m.get("acceptance", "机器") not in ACCEPTANCE: bad.append(f"{m.get('id')} 验收方式非法")
    return bad


def cmd_add(a):
    layer = f"项目:{a.project}" if a.project else "个人"
    f = PRIVATE / (f"projects/{a.project}/对策/对策.json" if a.project else "personal/对策/对策.json")
    with locked():
        nums = [int(re.sub(r"\D", "", m["id"]) or 0) for _, _, m in load_all()]
        cid = f"C-{max(nums, default=0) + 1}"
        ms = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        ms.append({"id": cid, "layer": layer, "desc": a.desc, "rules": a.rule or [], "scenes": a.scene or [],
                   "importance": a.importance, "confirmed_at": today(), "mechanism": "待定",
                   "artifacts": {"gates": [], "questions": [], "checklists": []},
                   "status": "待定机制", "acceptance": a.acceptance, "task": a.task})
        write(f, ms)
    print(f"已建 {cid}（{layer}）")
    rerender()


def cmd_set(a):
    with locked():
        f, m = find(a.id)
        ms = json.loads(f.read_text(encoding="utf-8"))
        m = next(x for x in ms if x["id"] == a.id)
        if a.mechanism:
            m["mechanism"] = a.mechanism
            if m["status"] == "待定机制": m["status"] = "执行中"
        for k, v in (("gates", a.gate), ("questions", a.question), ("checklists", a.checklist)):
            for x in v or []:
                if x not in m["artifacts"][k]: m["artifacts"][k].append(x)
        for x in a.drop or []:  # 执行件只记当前有效的：失效或写错的移除
            for k in m["artifacts"]:
                if x in m["artifacts"][k]: m["artifacts"][k].remove(x)
        if a.status: m["status"] = a.status
        if getattr(a, "acceptance", None): m["acceptance"] = a.acceptance  # 其他脚本构造参数时可不带
        if a.rule: m["rules"] = a.rule  # 关联规则只存 ID；规则合并、改号或写错时整组替换
        if a.confirm or a.mechanism or a.status: m["confirmed_at"] = today()
        write(f, ms)
    print(f"已更新 {a.id}：机制 {m['mechanism']}，状态 {m['status']}")
    rerender()


def cmd_retire(a):
    with locked():
        f, _ = find(a.id)
        ms = json.loads(f.read_text(encoding="utf-8"))
        m = next(x for x in ms if x["id"] == a.id)
        if a.replaced_by:
            if not a.approval:
                raise SystemExit("两条对策合一由用户人眼判（错误闭环方案第三节）：--replaced-by 要写 --approval 用户确认原话")
            find(a.replaced_by)
        m.update(status="退役", retired_note=a.note, confirmed_at=today())
        if a.replaced_by: m.update(replaced_by=a.replaced_by, approval=a.approval)
        write(f, ms)
    print(f"已退役 {a.id}")
    rerender()


def cmd_list(a):
    for _, layer, m in load_all():
        print(f"{m['id']}  {layer}  {m['mechanism']}  {m['status']}  {m['desc']}")
    bad = check()
    print(f"对策库自检：{len(load_all())} 条，{len(bad)} 处问题" + ("".join(f"\n  {b}" for b in bad)))
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="cmd", required=True)
    ad = sp.add_parser("add"); ad.add_argument("--desc", required=True); ad.add_argument("--rule", action="append")
    ad.add_argument("--scene", action="append", required=True); ad.add_argument("--importance", choices=IMPORTANCE, default="中")
    ad.add_argument("--acceptance", choices=ACCEPTANCE, default="机器")
    ad.add_argument("--project"); ad.add_argument("--task", required=True)
    st = sp.add_parser("set"); st.add_argument("id"); st.add_argument("--mechanism", choices=MECHS)
    st.add_argument("--gate", action="append"); st.add_argument("--question", action="append"); st.add_argument("--checklist", action="append")
    st.add_argument("--status", choices=STATUSES); st.add_argument("--confirm", action="store_true")
    st.add_argument("--acceptance", choices=ACCEPTANCE)
    st.add_argument("--rule", action="append", help="整组替换关联规则")
    st.add_argument("--drop", action="append", help="移除一条执行件（原文）")
    rt = sp.add_parser("retire"); rt.add_argument("id"); rt.add_argument("--note", required=True); rt.add_argument("--replaced-by"); rt.add_argument("--approval")
    sp.add_parser("list")
    a = p.parse_args()
    sys.exit({"add": cmd_add, "set": cmd_set, "retire": cmd_retire, "list": cmd_list}[a.cmd](a) or 0)


if __name__ == "__main__":
    main()
