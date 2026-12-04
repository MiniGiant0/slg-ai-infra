#!/usr/bin/env python3
"""纠错台账记录脚本：错误闭环·收集环的唯一写入口。

规则源：docs/设计/规则方案页/错误闭环方案.html 第二节「收集」、第三节「处理」；处理技能 error-process 调用。
只记事实、证据和裁决记录，不判对错，不调模型。

每次写入后重出展示页（view.py）。
台账：私有仓 personal/纠错/YYYY-MM.jsonl（--project P 时为 projects/P/纠错/），一行一条。
两仓：SAI_HOME、SAI_PRIVATE；缺省为本脚本往上三级、其同级的 SAI-private。

用法：
  record.py add --source ai-user --note "用户原话" --summary "一句话" \
      --transcript 转录.jsonl --reply-uuid UUID [--client claude] [--model M]
  record.py add --source human --signal 推翻 --quote 会话:UUID ... --confirm "用户确认原话"
  record.py add --source verify --question Q-1 --question-ver 指纹 --run 运行号 --rate 1.0→0.6 --archive 路径
  处理环每次写入都带 --by 交叉裁决|用户|本会话·对方调不通 --ruling "对方提议；裁决理由"，记进项的 rulings
  record.py claim E-1 --item "错误项描述" [--item ...] --by .. --ruling ..   # 领取：待查→处理中，拆项；处理中→续做
  record.py step E-1 1 --verdict 成立·需对策 --basis "规则ID 短引 版本" --who AI   # 核实
  record.py step E-1 1 --cause 主因 [--cause-extra 伴随原因 ...]                    # 归因
  record.py step E-1 1 --countermeasure 对策ID | --no-similar                       # 归到对策
  record.py step E-1 1 [--mechanism 闸门|固定格式+闸门|行为题|检查清单]            # 定机制：写到所归对策上，项里不存
  record.py step E-1 1 --result 证据 [--result ...] [--rule-change --approval "用户批准原话"]  # 执行
  record.py show E-1                       # 看单条：原话、证据、各项、所涉对策
  record.py hold E-1 1 --kind 缺信息 --ask "要问用户的一句话"   # 暂停；等用户类的下一次写入须 --by 用户
  record.py back E-1 1 --to 定机制 --by .. --ruling ..           # 退回重做，该步及之后字段清空、旧值留进 rulings
  record.py list --holds                   # 列出暂停的项
  record.py drop E-1 2 --quote "用户原话"     # 撤项：任一状态可撤，项标已撤、内容保留，按未撤项重新汇总
  record.py close E-1 --run 运行号 --version 条目版本 [--note 结果摘要]          # 验证全过：待测→已结束（rule-eval 台账出口调用）
  record.py reopen E-1 --run 运行号 --version 条目版本 --item 1 [--item ...] --reason "不过的对策与原因"
                                           # 验证不过：待测→处理中，指定项退回「执行」步（旧执行证据留进 rulings）
  record.py version E-1                    # 打印条目版本（台账出口判定时记下，写前比较）
  record.py check      # 按来源核对必填证据（自检 K4）
  record.py list [--status 待查]
"""
import argparse, hashlib, json, os, re, subprocess, sys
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


def used_in_history(pre):
    """私有仓台账目录 git 历史里出现过的同日序号：已删条目的编号也算用过，不复用。"""
    paths = [str(d.relative_to(PRIVATE)) for d in ledger_dirs()]
    try:
        out = subprocess.run(["git", "-C", str(PRIVATE), "log", "--all", "-p", "--format=", "-G", re.escape(pre),
                              "--", *paths], capture_output=True, text=True, check=True).stdout
    except Exception:
        return []
    return [int(n) for n in re.findall(re.escape(pre) + r"(\d+)", out)]


def next_id(day, existing):
    pre = f"E-{day}-"
    nums = [int(e["id"][len(pre):]) for _, _, e in existing if e["id"].startswith(pre)]
    nums += used_in_history(pre)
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
BY = ["交叉裁决", "用户", "本会话·对方调不通"]  # P2：另一家提议、本会话裁决；四类与缺信息归用户
HOLD_USER = ["产品与业务边界", "外部资源", "对外或不可逆", "人眼验收", "改规则批准", "缺信息"]  # 改规则批准：G1 改动单  # 等用户：解除须 --by 用户
HOLD_KINDS = HOLD_USER + ["执行失败"]  # 执行失败：本会话修好重跑即解除
STEP_FIELDS = {"核实": ["verdict", "basis", "who"], "归因": ["cause", "cause_extra"], "归到对策": ["countermeasure"],
               "定机制": [], "执行": ["result", "approval"]}


def ruling(a, step, **extra):
    return {"step": step, "by": a.by, "ruling": a.ruling, "at": datetime.now(TZ).isoformat(timespec="seconds"), **extra}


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
    if e["status"] == "处理中":
        print(f"{a.id} 已在处理中，续做：")
        for x in e["items"]:
            h = f"（暂停：{x['hold']['kind']}，{x['hold']['ask']}）" if x.get("hold") else ""
            print(f"  第 {x['no']} 项 {x['step']}{h}  {x['desc']}")
        return
    if e["status"] != "待查":
        raise SystemExit(f"领取失败：{a.id} 状态是「{e['status']}」，已处理过；用户不同意时另记一条")
    if not (a.item and a.by and a.ruling):
        raise SystemExit("领取要写 --item（至少一项）--by --ruling")
    e["status"] = "处理中"
    e["items"] = [{"no": i + 1, "desc": d, "step": "核实", "rulings": [ruling(a, "拆项")]} for i, d in enumerate(a.item)]
    print(f"已领取 {a.id}：处理中，拆出 {len(a.item)} 项")
    save_rows(rows)


def cmd_step(a):
    """写下当前步骤的内容并推进；按出口规则判项完成；全部项完成时汇总为待测／已结束。"""
    rows = load_all(); e = find(rows, a.id)
    if e["status"] != "处理中":
        raise SystemExit(f"失败：{a.id} 状态是「{e['status']}」，不在处理中")
    it = _item(e, a.no)
    st = it["step"]
    if st == "完成":
        raise SystemExit(f"第 {a.no} 项已完成")
    if not (a.by and a.ruling):
        raise SystemExit("每一步都要写 --by 与 --ruling（对方提议；裁决理由）")
    h = it.get("hold")
    if h and h["kind"] in HOLD_USER and a.by != "用户":
        raise SystemExit(f"第 {a.no} 项暂停等用户（{h['kind']}：{h['ask']}），写入须 --by 用户")
    if st == "归因" and it.get("who") in ("人", "共同") and a.by != "用户":
        raise SystemExit("谁错为「人」「共同」时，归因由用户定（--by 用户）")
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
                                                checklist=None, status=None, confirm=False, rule=None, drop=None))
        elif m["mechanism"] == "待定":
            raise SystemExit(f"定机制要写 --mechanism，取 {MECHS}（{m['id']} 还没定机制）")
        it["step"] = "执行"
    elif st == "执行":
        if not a.result:
            raise SystemExit("执行要写 --result（规则 ID、闸门脚本、题号、提交号）")
        if a.rule_change and not a.approval:
            raise SystemExit("动了规则（--rule-change）要写 --approval：用户批准改动单的那条回复")
        it["result"] = a.result; it["step"] = "完成"
        if a.approval:
            it["approval"] = a.approval
    it.pop("hold", None)
    it.setdefault("rulings", []).append(ruling(a, st))
    print(f"{a.id} 第 {a.no} 项：{st} → {it['step']}")
    if summarize(e):
        print(f"{a.id} 全部项完成 → {e['status']}")
    save_rows(rows)


def live_items(e):
    """未撤的项：汇总、验收、复发计数只看这些（错误闭环方案第三节「撤项」）。"""
    return [x for x in e.get("items") or [] if not x.get("dropped")]


def summarize(e):
    """按未撤的项汇总：全部完成时定待测／已结束；全撤也算已结束。返回是否改了状态。"""
    live = live_items(e)
    if all(x["step"] == "完成" for x in live):
        new = "待测" if any(x.get("verdict") in ("成立·需对策", "新要求") for x in live) else "已结束"
        if new != e["status"]:
            e["status"] = new
            return True
    return False


def cmd_drop(a):
    """撤项：用户撤掉某一项，须附原话；项标已撤、内容和裁决记录保留，按其余未撤项重新汇总。"""
    rows = load_all(); e = find(rows, a.id)
    if e["status"] == "待查":
        raise SystemExit(f"失败：{a.id} 还没领取、没有项")
    it = _item(e, a.no)
    if it.get("dropped"):
        raise SystemExit(f"第 {a.no} 项已撤")
    it["dropped"] = {"quote": a.quote, "at": datetime.now(TZ).isoformat(timespec="seconds")}
    it.pop("hold", None)
    old = e["status"]
    summarize(e)
    print(f"{a.id} 第 {a.no} 项已撤；条目 {old}" + (f" → {e['status']}" if e["status"] != old else "（状态不变）"))
    save_rows(rows)


def _item(e, no, allow_dropped=False):
    it = next((x for x in e.get("items", []) if x["no"] == no), None)
    if not it:
        raise SystemExit(f"失败：{e['id']} 没有第 {no} 项")
    if it.get("dropped") and not allow_dropped:
        raise SystemExit(f"失败：{e['id']} 第 {no} 项已撤，不再推进、暂停或退回")
    return it


def cmd_show(a):
    e = find(load_all(), a.id)
    print(json.dumps(e, ensure_ascii=False, indent=1))
    ms = sorted({x["countermeasure"] for x in e.get("items", []) if str(x.get("countermeasure", "")).startswith("C-")})
    if ms:
        sys.path.insert(0, str(Path(__file__).resolve().parent)); import measures
        for mid in ms:
            print(f"--- 对策 {mid}"); print(json.dumps(measures.find(mid)[1], ensure_ascii=False, indent=1))


def cmd_hold(a):
    rows = load_all(); e = find(rows, a.id)
    if e["status"] != "处理中":
        raise SystemExit(f"失败：{a.id} 状态是「{e['status']}」，不在处理中")
    it = _item(e, a.no)
    if it["step"] == "完成":
        raise SystemExit(f"第 {a.no} 项已完成，不能暂停")
    it["hold"] = {"kind": a.kind, "ask": a.ask, "step": it["step"], "at": datetime.now(TZ).isoformat(timespec="seconds")}
    print(f"{a.id} 第 {a.no} 项暂停在「{it['step']}」：{a.kind}")
    save_rows(rows)


def cmd_back(a):
    rows = load_all(); e = find(rows, a.id)
    if e["status"] != "处理中":
        raise SystemExit(f"失败：{a.id} 状态是「{e['status']}」，不在处理中")
    it = _item(e, a.no)
    cur = len(STEPS) if it["step"] == "完成" else STEPS.index(it["step"])
    to = STEPS.index(a.to)
    if to >= cur:
        raise SystemExit(f"只能退回到当前步「{it['step']}」之前")
    old = {k: it.pop(k) for s in STEPS[to:] for k in STEP_FIELDS[s] if k in it}
    it.pop("hold", None)
    it.setdefault("rulings", []).append(ruling(a, "退回", to=a.to, old=old))
    it["step"] = a.to
    print(f"{a.id} 第 {a.no} 项退回到「{a.to}」，清空 {list(old)}")
    save_rows(rows)


def entry_version(e):
    """条目版本：整条规范化后的指纹。台账出口判定时记下，写前比较，不一致说明已被别的流程改过。"""
    return hashlib.sha256(json.dumps(e, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def _exit_guard(e, a):
    """验证出口写入前的检查。返回 None 可写；否则返回跳过原因（同一轮已写过、不在待测、版本不一致）。"""
    if any(x.get("run") == a.run for x in e.get("acceptance", [])):
        return f"运行号 {a.run} 已写过，跳过"
    if e["status"] != "待测":
        return f"状态是「{e['status']}」，不在待测，跳过"
    if entry_version(e) != a.version:
        return f"条目版本 {entry_version(e)} 与判定时 {a.version} 不一致（已被别的流程改过），跳过"
    return None


def cmd_close(a):
    rows = load_all(); e = find(rows, a.id)
    why = _exit_guard(e, a)
    if why:
        print(f"{a.id} {why}"); return 3
    e["status"] = "已结束"
    e.setdefault("acceptance", []).append({"run": a.run, "result": "已结束", "note": a.note or "",
                                           "at": datetime.now(TZ).isoformat(timespec="seconds")})
    print(f"{a.id} 验证全过：待测 → 已结束")
    save_rows(rows)


def cmd_reopen(a):
    rows = load_all(); e = find(rows, a.id)
    why = _exit_guard(e, a)
    if why:
        print(f"{a.id} {why}"); return 3
    its = [_item(e, n) for n in a.item]
    for it in its:
        if it["step"] != "完成" or not str(it.get("countermeasure", "")).startswith("C-"):
            raise SystemExit(f"{a.id} 第 {it['no']} 项不是已完成且挂对策的项，不能按验证不过退回")
    for it in its:  # 同 back：执行步及之后的字段清空，旧值留进 rulings
        old = {k: it.pop(k) for k in STEP_FIELDS["执行"] if k in it}
        it.setdefault("rulings", []).append({"step": "退回", "by": "rule-eval", "ruling": a.reason, "run": a.run, "to": "执行", "old": old,
                                             "at": datetime.now(TZ).isoformat(timespec="seconds")})
        it["step"] = "执行"
    e["status"] = "处理中"
    e.setdefault("acceptance", []).append({"run": a.run, "result": "回处理环", "items": a.item, "note": a.reason,
                                           "at": datetime.now(TZ).isoformat(timespec="seconds")})
    print(f"{a.id} 验证不过：待测 → 处理中，第 {'、'.join(map(str, a.item))} 项退回「执行」")
    save_rows(rows)


def cmd_version(a):
    print(entry_version(find(load_all(), a.id)))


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
        if a.holds:
            for x in e.get("items", []):
                if x.get("hold"):
                    print(f"{e['id']} 第 {x['no']} 项  {x['hold']['step']}  {x['hold']['kind']}  {x['hold']['ask']}")
            continue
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
    cl = sp.add_parser("claim"); cl.add_argument("id"); cl.add_argument("--item", action="append")
    stp = sp.add_parser("step"); stp.add_argument("id"); stp.add_argument("no", type=int)
    bk = sp.add_parser("back"); bk.add_argument("id"); bk.add_argument("no", type=int); bk.add_argument("--to", choices=STEPS, required=True)
    for x in (cl, stp, bk):
        x.add_argument("--by", choices=BY); x.add_argument("--ruling")
    hd = sp.add_parser("hold"); hd.add_argument("id"); hd.add_argument("no", type=int)
    hd.add_argument("--kind", choices=HOLD_KINDS, required=True); hd.add_argument("--ask", required=True)
    sh = sp.add_parser("show"); sh.add_argument("id")
    dp = sp.add_parser("drop"); dp.add_argument("id"); dp.add_argument("no", type=int); dp.add_argument("--quote", required=True)
    stp.add_argument("--rule-change", action="store_true"); stp.add_argument("--approval")
    stp.add_argument("--verdict", choices=VERDICTS); stp.add_argument("--basis"); stp.add_argument("--who", choices=["AI", "人", "共同"])
    stp.add_argument("--cause"); stp.add_argument("--cause-extra", action="append")
    stp.add_argument("--countermeasure"); stp.add_argument("--no-similar", action="store_true")
    stp.add_argument("--mechanism", choices=MECHS); stp.add_argument("--result", action="append")
    for nm in ("close", "reopen"):
        x = sp.add_parser(nm); x.add_argument("id"); x.add_argument("--run", required=True); x.add_argument("--version", required=True)
        if nm == "close":
            x.add_argument("--note")
        else:
            x.add_argument("--item", type=int, action="append", required=True); x.add_argument("--reason", required=True)
    vs = sp.add_parser("version"); vs.add_argument("id")
    sp.add_parser("check")
    ls = sp.add_parser("list"); ls.add_argument("--status"); ls.add_argument("--holds", action="store_true")
    a = p.parse_args()
    if a.cmd == "back" and not (a.by and a.ruling):
        raise SystemExit("退回要写 --by 与 --ruling")
    sys.exit({"add": cmd_add, "claim": cmd_claim, "step": cmd_step, "back": cmd_back, "hold": cmd_hold, "show": cmd_show,
              "check": cmd_check, "list": cmd_list, "drop": cmd_drop, "close": cmd_close, "reopen": cmd_reopen, "version": cmd_version}[a.cmd](a) or 0)


if __name__ == "__main__":
    main()
