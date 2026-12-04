#!/usr/bin/env python3
"""rule-eval 台账出口：读 closeday 规则侧报告，判定每条对策和每个待测条目，经 record.py、measures.py 写状态。

规则源：docs/设计/规则方案页/错误闭环方案.html 第四节「验证」；设计见任务方案页 2026-12-04《#2 规则验收技能》第四节。
只读本轮报告 JSON、对策库、台账；状态只经 record.py（close／reopen）、measures.py（set）写入。

用法：python3 -I global/engine/eval/ledger_exit.py --report 报告.json [--dry-run]
  --dry-run  只判定、打印，不写台账与对策库
出口操作记录：报告同目录 <报告名>-出口.json。先写下每条要做的写入，逐项完成打标；中断后再跑，按记录续做未完成项，不重新判定。
跨轮公共锁：与 closeday 共用（closeday.common_lock），日跑、规则侧、台账出口不同时跑。
"""
import argparse, json, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / "errors"))
import fp  # noqa: E402
from closeday import PUBLIC, PRIVATE, REPOS, REPO_OF, common_lock, measures_snapshot, load_json, dump  # noqa: E402
import record, measures  # noqa: E402

REPO_NAME = {"SAI": "公开仓", "SAI-private": "私有仓"}
PEND = "待定"


def live_questions():
    out = {}
    for name, (repo, eval_rel) in REPOS.items():
        for f in sorted((repo / eval_rel / "题").glob("*.json")):
            for q in json.loads(f.read_text(encoding="utf-8")):
                out[q["id"]] = (name, q)
    return out


def gate_alive(ref, gfp):
    """闸门指针「仓:路径#符号」是否还在：文件在（快照指纹非 None），且有 #符号 时文件里能按词边界找到该符号。"""
    if gfp is None:
        return False
    repo, _, rel = ref.partition(":")
    path, _, sym = rel.partition("#")
    if not sym:
        return True
    p = REPO_OF.get(repo, Path("/nonexistent")) / path
    return p.is_file() and re.search(rf"(?<![\w]){re.escape(sym)}(?![\w])", p.read_text(encoding="utf-8")) is not None


class Judge:
    def __init__(self, rep):
        self.rep = rep
        acc = rep.get("acceptance") or {}
        self.snap_q, self.snap_m = acc.get("questions") or {}, acc.get("measures") or {}
        self.cur_m = measures_snapshot()
        self.checklists = {m["id"]: m.get("artifacts", {}).get("checklists", []) for _, _, m in measures.load_all()}
        self.live = live_questions()
        self.rules = fp.Rules(PUBLIC, PRIVATE)
        self.hooks = {x["id"]: x for rows in (rep.get("hooks") or {}).values() for x in rows}
        self.cache = {}

    def question(self, ref):
        """一道题的结果：(过|不过|待定·原因, 说明)。"""
        repo, _, qid = ref.rpartition(":")
        hit = self.live.get(qid)
        if not hit or (repo and REPO_NAME.get(repo) != hit[0]):
            return "待定·引用错误", f"{ref} 题号悬空"
        q = hit[1]
        if q.get("status") == "退役":
            return None, f"{qid} 已退役"
        sq = self.snap_q.get(qid)
        if not sq or sq.get("q") != fp.qfp(q) or sq.get("basis") != fp.current(q, self.rules):
            return "待定·版本不匹配", f"{qid} 本轮之后题或依据改过（或本轮快照里没有）"
        t = q.get("type")
        if t == "行为":
            v = (self.rep.get("verdicts") or {}).get(qid)
            if not v:
                return "待定·出错", f"{qid} 本轮没跑到，也没有可沿用的结论"
            if v["verdict"] == "不过":
                return "不过", f"{qid} 正跑 {v.get('rate')}"
            if v["verdict"] != "过":
                return "待定·出错", f"{qid} 汇总结论「{v['verdict']}」"
            if v.get("status") == "草稿":
                rv = (self.rep.get("reverse") or {}).get(qid) or {}
                miss = [r for r in v.get("targets") or [] if r not in rv]
                if miss:
                    return "待定·出错", f"{qid} 草稿题反跑缺 {'、'.join(miss)}"
                bad = [f"删 {k} {x['result']}" for k, x in rv.items() if x["result"] != "挂"]
                if any(x["result"] == "出错" for x in rv.values()):
                    return "待定·出错", f"{qid} 反跑出错：{'，'.join(bad)}"
                if bad:
                    return "待定·待改题", f"{qid} 草稿题反跑没挂：{'，'.join(bad)}"
            return "过", qid
        if t == "机制":
            h = self.hooks.get(qid)
            if not h:
                return "待定·出错", f"{qid} 本轮机制题没有结果"
            for c in ("claude", "codex"):
                x = h.get(c)
                if not x:
                    return "待定·出错", f"{qid} {c} 侧没有结果"
                if x["正跑"] == "不过":
                    return "不过", f"{qid} {c} 正跑不过"
                if x["正跑"] != "过" or x["反跑"] == "出错":
                    return "待定·出错", f"{qid} {c} 正跑 {x['正跑']}、反跑 {x['反跑']}"
                want = "挂（题有效）" if h.get("expect_block") else "不适用"
                if x["反跑"] != want:
                    return "待定·待改题", f"{qid} {c} 反跑「{x['反跑']}」，应为「{want}」"
            return "过", qid
        return "待定·出错", f"{qid} 是{t}题，归 skill-eval，规则侧不跑"

    def measure(self, cid, seen=()):
        """一条对策的判定：{"result": 过|不过|待定, "reasons": [(类, 说明)]}。"""
        if cid in self.cache:
            return self.cache[cid]
        m = self.cur_m.get(cid)
        if not m:
            return {"result": PEND, "reasons": [("引用错误", f"对策 {cid} 不存在")]}
        if m["status"] == "退役":
            rb = m.get("replaced_by")
            if not rb:
                return {"result": PEND, "reasons": [("引用错误", f"{cid} 已退役且无取代者")]}
            if rb in seen or rb == cid:
                return {"result": PEND, "reasons": [("引用错误", f"{cid} 取代关系成环")]}
            r = self.measure(rb, (*seen, cid))
            return {**r, "via": rb}
        sm = self.snap_m.get(cid)
        if not sm or sm.get("questions") != m["questions"] or sm.get("gates") != m["gates"]:
            r = {"result": PEND, "reasons": [("版本不匹配", f"{cid} 本轮之后挂题或闸门改过（或本轮快照里没有）")]}
            self.cache[cid] = r
            return r
        res = [x for x in (self.question(ref) for ref in m["questions"]) if x[0]]
        dangling = [g for g in m["gates"] if not gate_alive(g, m["gates"][g])]
        if dangling:
            r = {"result": PEND, "reasons": [("引用错误", f"{cid} 闸门悬空（文件或符号找不到）：{'、'.join(dangling)}")]}
        elif not res and not m["gates"]:
            if self.checklists.get(cid):
                r = {"result": PEND, "reasons": [("待人眼", f"{cid} 只有检查清单，没有有效的题也没有闸门，交用户人眼验收（G1）")]}
            else:
                r = {"result": PEND, "reasons": [("引用错误", f"{cid} 有效的题和闸门都没有，也没有检查清单")]}
        elif not res:
            r = ({"result": PEND, "reasons": [("待人眼", f"{cid} 闸门都在，交用户人眼验收（G1）")]}
                 if m.get("acceptance") == "人眼" else {"result": "过", "reasons": []})
        elif any(k == "不过" for k, _ in res):
            r = {"result": "不过", "reasons": [(k.replace("待定·", ""), w) for k, w in res if k != "过"]}
        elif any(k != "过" for k, _ in res):
            r = {"result": PEND, "reasons": [(k.replace("待定·", ""), w) for k, w in res if k != "过"]}
        elif m.get("acceptance") == "人眼":
            r = {"result": PEND, "reasons": [("待人眼", f"{cid} 机器部分全过，交用户人眼验收（G1）")]}
        else:
            r = {"result": "过", "reasons": []}
        self.cache[cid] = r
        return r


def plan(rep):
    """判定全部待测条目，返回 (结果, 操作列表)。"""
    j = Judge(rep)
    run = rep["run_id"]
    out, ops, set_ms = [], [], []
    for f, _, e in record.load_all():
        if e["status"] != "待测":
            continue
        its = [x for x in record.live_items(e) if str(x.get("countermeasure", "")).startswith("C-")]
        per = {x["countermeasure"]: j.measure(x["countermeasure"]) for x in its}
        bad = sorted(c for c, r in per.items() if r["result"] == "不过")
        pend = sorted(c for c, r in per.items() if r["result"] == PEND)
        ver = record.entry_version(e)
        if not its:
            res = "保持待测"; why = "没有挂对策的项"
        elif bad:
            res = "回处理环"
            why = "；".join(f"{c} 不过：{'，'.join(w for _, w in per[c]['reasons'])}" for c in bad)
            if pend:
                why += "；另有待定：" + "；".join(f"{c}（{'，'.join(k + '：' + w for k, w in per[c]['reasons'])}）" for c in pend)
            for c in bad:
                if c not in set_ms:
                    set_ms.append(c)
            ops.append({"op": "reopen", "id": e["id"], "version": ver, "items": [x["no"] for x in its if x["countermeasure"] in bad],
                        "reason": f"rule-eval {run}：{why}", "done": False})
        elif pend:
            res = "保持待测"
            why = "；".join(f"{c}（{'，'.join(k + '：' + w for k, w in per[c]['reasons'])}）" for c in pend)
        else:
            res = "已结束"; why = "挂的对策全部过：" + "、".join(sorted(per))
            ops.append({"op": "close", "id": e["id"], "version": ver, "note": f"rule-eval {run}：{why}", "done": False})
        out.append({"id": e["id"], "ledger": str(f.relative_to(PRIVATE)), "result": res, "why": why,
                    "measures": {c: r for c, r in per.items()}})
    # 对策转执行中排在条目写入之前：条目已退回而对策还是已落地，会让下一轮误判
    ops = [{"op": "measure_set", "id": c, "status": "执行中", "done": False} for c in set_ms
           if j.cur_m.get(c, {}).get("status") == "已落地"] + ops
    return out, ops


def apply(op, run):
    ns = argparse.Namespace
    if op["op"] == "measure_set":
        measures.cmd_set(ns(id=op["id"], mechanism=None, gate=None, question=None, checklist=None, status=op["status"],
                            confirm=False, rule=None, drop=None, acceptance=None))
        return "完成"
    if op["op"] == "close":
        rc = record.cmd_close(ns(id=op["id"], run=run, version=op["version"], note=op["note"]))
    else:
        rc = record.cmd_reopen(ns(id=op["id"], run=run, version=op["version"], item=op["items"], reason=op["reason"]))
    return "跳过" if rc == 3 else "完成"


def main():
    ap = argparse.ArgumentParser(description="rule-eval 台账出口")
    ap.add_argument("--report", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    rp = Path(a.report).resolve()
    rep = load_json(rp)
    if not rep or rep.get("side") != "rule" or not rep.get("run_id") or "acceptance" not in rep:
        sys.exit(f"不是规则侧报告（缺 side=rule、run_id 或 acceptance）：{rp}")
    lock = common_lock(f"ledger_exit 运行号 {rep['run_id']}")
    log = rp.with_name(rp.stem + "-出口.json")
    rec = load_json(log)
    if rec and rec.get("run_id") == rep["run_id"]:
        print(f"续做出口操作记录 {log}")
    else:
        out, ops = plan(rep)
        rec = {"run_id": rep["run_id"], "report": str(rp), "entries": out, "ops": ops}
        if a.dry_run:
            print(json.dumps(rec, ensure_ascii=False, indent=1)); return
        dump(log, rec)
    for op in rec["ops"]:
        if op["done"]:
            continue
        try:
            op["status"] = apply(op, rep["run_id"])
        except SystemExit as e:
            op["status"] = f"失败：{e}"
            dump(log, rec)
            raise
        op["done"] = True
        dump(log, rec)
    lock.close()
    n = {}
    for x in rec["entries"]:
        n[x["result"]] = n.get(x["result"], 0) + 1
        print(f"{x['id']}  {x['result']}  {x['why']}")
    for op in rec["ops"]:
        if op.get("status") == "跳过":
            print(f"{op['id']} 写入跳过（状态或版本已变，见上方输出）")
    print("台账出口：" + "，".join(f"{k} {v} 条" for k, v in n.items()) + f"；操作记录 {log}")


if __name__ == "__main__":
    main()
