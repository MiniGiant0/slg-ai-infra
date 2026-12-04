#!/usr/bin/env python3
"""纠错台账记录脚本：错误闭环·收集环的唯一写入口。

规则源：docs/设计/规则方案页/错误闭环方案.html 第二节「收集」。
只记事实和证据，不判对错，不调模型。

每次写入后重出展示页（view.py）。
台账：私有仓 personal/纠错/YYYY-MM.jsonl（--project P 时为 projects/P/纠错/），一行一条。
两仓：SAI_HOME、SAI_PRIVATE；缺省为本脚本往上三级、其同级的 SAI-private。

用法：
  record.py add --source ai-user --note "用户原话" --summary "一句话" \
      --transcript 转录.jsonl --reply-uuid UUID [--client claude] [--model M]
  record.py add --source human --signal 推翻 --quote 会话:UUID ... --confirm "用户确认原话"
  record.py add --source verify --question Q-1 --question-ver 指纹 --run 运行号 --rate 1.0→0.6 --archive 路径
  record.py claim E-1 --item "错误项描述" [--item ...]   # 领取：待查→处理中，拆项，每项从核实开始
  record.py step E-1 1 --verdict 成立·需对策 --basis "规则ID 短引 版本" --who AI   # 核实
  record.py step E-1 1 --cause 主因 [--cause-extra 伴随原因 ...]                    # 归因
  record.py step E-1 1 --countermeasure 对策ID | --no-similar                       # 归到对策
  record.py step E-1 1 [--mechanism 闸门|固定格式+闸门|行为题|检查清单]            # 定机制：写到所归对策上，项里不存
  record.py step E-1 1 --result 证据 [--result ...]                                 # 执行
  record.py check      # 按来源核对必填证据（自检 K4）
  record.py list [--status 待查]
"""
import argparse, json, os, re, subprocess, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

PUBLIC = Path(os.environ.get("SAI_HOME") or Path(__file__).resolve().parents[3]).resolve()
PRIVATE = Path(os.environ.get("SAI_PRIVATE") or PUBLIC.parent / "SAI-private").resolve()
TZ = timezone(timedelta(hours=8))

SOURCES = {"ai-user": "AI 的错，用户指出", "human": "人的错", "verify": "closeday 反馈的错"}
INIT_STATUS = {"ai-user": "待查", "human": "待查", "verify": "待查"}  # 人的错在对话里经用户确认后才写入
STATUSES = {"待查", "处理中", "已结束", "待测"}  # 不设合并：是否同一件事由用户人眼检查
WHO = {"AI", "人", "待定"}
DEFAULT_WHO = {"ai-user": "AI", "human": "人", "verify": "待定"}
COMMON_REQ = ["at", "client", "session", "cwd", "rules_ver"]
SOURCE_REQ = {
    "ai-user": ["reply", "prev_user", "model"],
    "human": ["signal", "quotes", "confirm"],
    "verify": ["question", "question_ver", "run", "rate", "archive"],
}
SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|(?i:(?:api[_-]?key|token|secret|password)\s*[:=]\s*)\S{8,})")


def ledger_dirs():
    yield PRIVATE / "personal/纠错"
    for d in (PRIVATE / "projects").glob("*/纠错"):
        yield d


def load_all():
    out = []
    for d in ledger_dirs():
        for f in sorted(d.glob("*.jsonl")):
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines()):
                if line.strip():
                    out.append((f, n, json.loads(line)))
    return out


def scrub(text, where, gaps):
    if not text:
        return text
    def rep(m):
        gaps.append(f"{where}: 第 {m.start()} 字起过滤 1 处机密")
        return "〔已过滤〕"
    return SECRET.sub(rep, text)


def git_head(repo):
    try:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return "未知"


def msg_text(r):
    c = r.get("message", {}).get("content")
    if isinstance(c, str):
        return c
    return "".join(x.get("text", "") for x in c or [] if isinstance(x, dict) and x.get("type") == "text")


def from_transcript(path, uuid):
    """取出错回复全文（同一轮连续的 assistant 文本合并）及其之前的那条用户消息。"""
    rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    idx = next((i for i, r in enumerate(rows) if r.get("uuid") == uuid), None)
    if idx is None:
        raise SystemExit(f"记录失败：转录里找不到回复 {uuid}")
    r = rows[idx]
    model = r.get("message", {}).get("model", "未知")
    prev = next((msg_text(rows[j]) for j in range(idx - 1, -1, -1)
                 if rows[j].get("type") == "user" and msg_text(rows[j]).strip()), "")
    return msg_text(r), prev, model, r.get("sessionId", ""), r.get("timestamp", "")


def next_id(day, existing):
    pre = f"E-{day}-"
    nums = [int(e["id"][len(pre):]) for _, _, e in existing if e["id"].startswith(pre)]
    return f"{pre}{max(nums, default=0) + 1:02d}"


def missing(e):
    ev = e.get("evidence", {})
    miss = [k for k in COMMON_REQ if not ev.get(k) and not (k == "session" and e.get("source") == "verify")]
    miss += [k for k in SOURCE_REQ.get(e.get("source"), []) if not ev.get(k)]
    bad = []
    if e.get("source") not in SOURCES: bad.append("source")
    if e.get("who") not in WHO: bad.append("who")
    if e.get("status") not in STATUSES: bad.append("status")
    return miss, bad


def cmd_add(a):
    gaps, ev = [], {}
    ev["client"] = a.client
    ev["cwd"] = a.cwd or os.getcwd()
    ev["rules_ver"] = {"公开仓": git_head(PUBLIC), "私有仓": git_head(PRIVATE)}
    ev["at"] = datetime.now(TZ).isoformat(timespec="seconds")
    ev["session"] = a.session or ""
    if a.source == "ai-user":
        if not (a.transcript and a.reply_uuid):
            raise SystemExit("记录失败：AI 的错需要 --transcript 和 --reply-uuid")
        reply, prev, model, sess, ts = from_transcript(a.transcript, a.reply_uuid)
        ev.update(reply=scrub(reply, "reply", gaps), prev_user=scrub(prev, "prev_user", gaps),
                  model=a.model or model, reply_uuid=a.reply_uuid, transcript=a.transcript, reply_at=ts)
        ev["session"] = ev["session"] or sess
        key = f"{a.client}|{ev['session']}|{a.reply_uuid}"
    elif a.source == "human":
        ev.update(signal=a.signal, quotes=[scrub(q, "quotes", gaps) for q in a.quote or []],
                  confirm=scrub(a.confirm or "", "confirm", gaps))
        key = f"{ev['session']}|{'|'.join(a.quote or [])[:200]}"
    else:
        ev.update(question=a.question, question_ver=a.question_ver, run=a.run, rate=a.rate, archive=a.archive)
        key = f"{a.question}|{a.question_ver}|{a.run}"
    if a.extra:
        ev["extra"] = [scrub(x, "extra", gaps) for x in a.extra]
    if gaps:
        ev["gaps"] = gaps

    existing = load_all()
    for _, _, e in existing:
        if e.get("key") == key:
            print(f"已存在 {e['id']}，合并不新增")
            return
    now = datetime.now(TZ)
    e = {"id": next_id(now.strftime("%Y%m%d"), existing), "source": a.source,
         "who": a.who or DEFAULT_WHO[a.source], "at": ev["at"],
         "note": scrub(a.note or "", "note", gaps), "summary": a.summary or "",
         "layer": f"项目:{a.project}" if a.project else "个人",
         "status": INIT_STATUS[a.source], "key": key, "evidence": ev, "items": []}
    miss, bad = missing(e)
    if miss or bad:
        raise SystemExit(f"记录失败：缺证据 {miss}，取值非法 {bad}")
    d = PRIVATE / (f"projects/{a.project}/纠错" if a.project else "personal/纠错")
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"{now:%Y-%m}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
    print(f"已记 {e['id']}（{SOURCES[a.source]}，{e['status']}）")
    sys.path.insert(0, str(Path(__file__).resolve().parent)); from view import render
    print(f"展示页已更新 {render()}")


STEPS = ["核实", "归因", "归到对策", "定机制", "执行"]
VERDICTS = ["不成立", "成立·一次性", "成立·需对策", "新要求"]  # 新要求：当时没有规则可判，用户新提；跳过归因
MECHS = ["闸门", "固定格式+闸门", "行为题", "检查清单"]


def save_rows(rows):
    files = {}
    for f, _, e in rows:
        files.setdefault(f, []).append(e)
    for f, es in files.items():
        f.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in es), encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent)); from view import render
    print(f"展示页已更新 {render()}")
    from measures_view import render as render_m
    print(f"对策展示页已更新 {render_m()}")


def find(rows, eid):
    for _, _, e in rows:
        if e["id"] == eid:
            return e
    raise SystemExit(f"找不到 {eid}")


def cmd_claim(a):
    """领取：待查→处理中，拆出至少一项，每项从核实开始。"""
    rows = load_all(); e = find(rows, a.id)
    if e["status"] != "待查":
        raise SystemExit(f"领取失败：{a.id} 状态是「{e['status']}」，只能领取待查")
    e["status"] = "处理中"
    e["items"] = [{"no": i + 1, "desc": d, "step": "核实"} for i, d in enumerate(a.item)]
    print(f"已领取 {a.id}：处理中，拆出 {len(a.item)} 项")
    save_rows(rows)


def cmd_step(a):
    """写下当前步骤的内容并推进；按出口规则判项完成；全部项完成时汇总为待测／已结束。"""
    rows = load_all(); e = find(rows, a.id)
    if e["status"] != "处理中":
        raise SystemExit(f"失败：{a.id} 状态是「{e['status']}」，不在处理中")
    it = next((x for x in e["items"] if x["no"] == a.no), None)
    if not it:
        raise SystemExit(f"失败：{a.id} 没有第 {a.no} 项")
    st = it["step"]
    need = lambda *k: [x for x in k if not getattr(a, x)]
    if st == "核实":
        req = ("verdict", "basis") if a.verdict == "新要求" else ("verdict", "basis", "who")
        if need(*req):
            raise SystemExit(f"核实要写 {' '.join('--' + x for x in req)}，缺 {need(*req)}")
        it.update(verdict=a.verdict, basis=a.basis)
        if a.who:
            it["who"] = a.who
        it["step"] = {"不成立": "完成", "新要求": "归到对策"}.get(a.verdict, "归因")
    elif st == "归因":
        if not a.cause:
            raise SystemExit("归因要写 --cause（可加 --cause-extra）")
        it.update(cause=a.cause, cause_extra=a.cause_extra or [])
        it["step"] = "归到对策"
    elif st == "归到对策":
        if a.no_similar:
            if it["verdict"] != "成立·一次性":
                raise SystemExit("--no-similar 只用于「成立·一次性」；需对策、新要求的要给 --countermeasure")
            it["countermeasure"] = "无（查过无同类）"; it["step"] = "完成"
        elif a.countermeasure:
            sys.path.insert(0, str(Path(__file__).resolve().parent)); import measures
            measures.find(a.countermeasure)  # 对策须已在对策库（measures.py add）
            if it["verdict"] == "成立·一次性":
                it["verdict"] = "成立·需对策"; print("查到同类，结论改为「成立·需对策」")
            it["countermeasure"] = a.countermeasure; it["step"] = "定机制"
        else:
            raise SystemExit("归到对策要写 --countermeasure 对策ID 或 --no-similar")
    elif st == "定机制":
        # 机制只记在对策库（方案页第三节「不在项里另存」）：写到该项所归对策上
        sys.path.insert(0, str(Path(__file__).resolve().parent)); import measures
        _, m = measures.find(it["countermeasure"])
        if a.mechanism:
            measures.cmd_set(argparse.Namespace(id=m["id"], mechanism=a.mechanism, gate=None, question=None,
                                                checklist=None, status=None, confirm=False))
        elif m["mechanism"] == "待定":
            raise SystemExit(f"定机制要写 --mechanism，取 {MECHS}（{m['id']} 还没定机制）")
        it["step"] = "执行"
    elif st == "执行":
        if not a.result:
            raise SystemExit("执行要写 --result（规则 ID、闸门脚本、题号、提交号）")
        it["result"] = a.result; it["step"] = "完成"
    else:
        raise SystemExit(f"第 {a.no} 项已完成")
    print(f"{a.id} 第 {a.no} 项：{st} → {it['step']}")
    if all(x["step"] == "完成" for x in e["items"]):
        e["status"] = "待测" if any(x.get("verdict") in ("成立·需对策", "新要求") for x in e["items"]) else "已结束"
        print(f"{a.id} 全部项完成 → {e['status']}")
    save_rows(rows)


def cmd_check(a):
    bad_n = 0
    seen = {}
    for f, n, e in load_all():
        miss, bad = missing(e)
        if e["id"] in seen:
            bad.append(f"编号重复（{seen[e['id']]}）")
        seen[e["id"]] = f"{f.name}:{n + 1}"
        if miss or bad:
            bad_n += 1
            print(f"{e['id']} {f.name}:{n + 1} 缺 {miss} 非法 {bad}")
    print(f"纠错台账自检：{len(seen)} 条，{bad_n} 条不合格")
    return 1 if bad_n else 0


def cmd_list(a):
    for _, _, e in load_all():
        if a.status and e["status"] != a.status:
            continue
        print(f"{e['id']}  {e['who']}  {SOURCES.get(e['source'], e['source'])}  {e['status']}  {e['summary'] or e['note'][:40]}")


def main():
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="cmd", required=True)
    ad = sp.add_parser("add")
    ad.add_argument("--source", choices=SOURCES, required=True)
    ad.add_argument("--who", choices=sorted(WHO))
    ad.add_argument("--note"); ad.add_argument("--summary")
    ad.add_argument("--client", default="claude"); ad.add_argument("--session"); ad.add_argument("--cwd")
    ad.add_argument("--project")
    ad.add_argument("--transcript"); ad.add_argument("--reply-uuid"); ad.add_argument("--model")
    ad.add_argument("--signal", choices=["推翻", "歧义", "澄清"]); ad.add_argument("--quote", action="append")
    ad.add_argument("--confirm")
    ad.add_argument("--question"); ad.add_argument("--question-ver"); ad.add_argument("--run")
    ad.add_argument("--rate"); ad.add_argument("--archive")
    ad.add_argument("--extra", action="append", help="补充事实，可多次")
    cl = sp.add_parser("claim"); cl.add_argument("id"); cl.add_argument("--item", action="append", required=True)
    stp = sp.add_parser("step"); stp.add_argument("id"); stp.add_argument("no", type=int)
    stp.add_argument("--verdict", choices=VERDICTS); stp.add_argument("--basis"); stp.add_argument("--who", choices=["AI", "人", "共同"])
    stp.add_argument("--cause"); stp.add_argument("--cause-extra", action="append")
    stp.add_argument("--countermeasure"); stp.add_argument("--no-similar", action="store_true")
    stp.add_argument("--mechanism", choices=MECHS); stp.add_argument("--result", action="append")
    sp.add_parser("check")
    ls = sp.add_parser("list"); ls.add_argument("--status")
    a = p.parse_args()
    sys.exit({"add": cmd_add, "claim": cmd_claim, "step": cmd_step, "check": cmd_check, "list": cmd_list}[a.cmd](a) or 0)


if __name__ == "__main__":
    main()
