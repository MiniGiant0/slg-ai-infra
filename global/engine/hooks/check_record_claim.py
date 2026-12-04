#!/usr/bin/env python3
"""
Stop hook: 回复里声称已把纠错记下，却没给出台账里真实存在的编号时打回。
规则源：SAI docs/设计/规则方案页/错误闭环方案.html R1 纠错入账有编号。对策 C-3（纠错台账 E-20261204-02）。
判定：去掉代码块、行内代码后，出现入账声明（已记 E-…／记下了／记下来了／已记下／已入账／记进台账）
      且回复里没有纠错台账中存在的编号（E-日期-序号）→ 打回。台账读不到时不拦。
"""
import sys, json, re, os
from pathlib import Path

CLAIM = re.compile(r"已记\s*E-\d|记下了|记下来了|已记下|已经记下|已入账|记进(了)?(纠错)?台账")  # 不含「已记录」：修改规则表等场合常用，免误拦
EID = re.compile(r"E-\d{8}-\d{2,}")


def stop_message(payload):
    lm = payload.get("last_assistant_message")
    if payload.get("hook_event_name") == "Stop" and isinstance(lm, str) and lm.strip():
        return lm
    return ""


def last_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()
    for line in reversed(lines[-200:]):
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if obj.get("type") != "assistant":
            continue
        content = (obj.get("message") or {}).get("content") or []
        texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        if texts:
            return "\n".join(texts)
    return ""


def ledger_ids():
    """纠错台账里的全部编号；读不到返回 None（不拦）。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "errors"))
        import record
        return {e["id"] for _, _, e in record.load_all()}
    except Exception:
        return None


def verdict(msg: str):
    t = re.sub(r"```.*?```", "", msg, flags=re.S)
    t = re.sub(r"`[^`]*`", "", t)
    if not CLAIM.search(t):
        return None
    ids = ledger_ids()
    if ids is None:
        return None
    if any(x in ids for x in EID.findall(msg)):
        return None
    return ("⚠️ [纠错入账] 回复说已记下，但没给出纠错台账里存在的编号。用户纠错要记时，用 record.py add 写进台账并报编号"
            "（只写记忆不算）；不是纠错入账的，换个说法。规则源：《错误闭环方案》R1，对策 C-3。")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if payload.get("stop_hook_active") is True:
        return 0
    msg = stop_message(payload)
    if not msg:
        path = payload.get("transcript_path") or ""
        if not path or not os.path.isfile(path):
            return 0
        try:
            msg = last_text(path)
        except Exception:
            return 0
    reason = verdict(msg) if msg.strip() else None
    if reason:
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
