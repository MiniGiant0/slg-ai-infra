#!/usr/bin/env python3
"""
Stop hook: 在 T3 里运行、当前上下文超过阈值、本会话还没交接过时打回，要求按交接格式开新线程接续。
规则源：SAI docs/设计/宪章/知识与记忆.html M1 会话接续。对策 C-5（纠错台账 E-20261204-05）。
判定：
  - 在 T3 里：环境变量 T3CODE_THREAD_ID 非空（不在 T3 里不检测）。
  - 上下文量：Claude 取转录里最后一条带 usage 的回复的 input_tokens＋cache_read_input_tokens＋cache_creation_input_tokens；
    Codex 取原始转录（codex_transcript_path）里最后一个 token_count 的 last_token_usage.input_tokens。
  - 超过阈值且本会话没有交接标记 → 写标记并打回；有标记不再拦（同一会话只触发一次）。
  - 阈值只在 M1 正文定义（「超过 N token」），本钩子从规则页读；读不到时不拦，在 stderr 报（边界机制题守住）。
  - 标记目录：SAI_HANDOFF_DIR，缺省 ~/.cache/sai/handoff；读不到用量时不拦。
"""
import sys, json, os, hashlib, re, html
from pathlib import Path

RULE_PAGE = Path(__file__).resolve().parents[3] / "docs/设计/宪章/知识与记忆.html"


def limit():
    """M1 条目正文里的「超过 N token」；读不到返回 None。"""
    try:
        t = RULE_PAGE.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'data-id="M1"[^>]*>(.*?)</li>', t, re.S)
    n = re.search(r"超过\s*(\d+)\s*token", html.unescape(re.sub(r"<[^>]+>", "", m.group(1)))) if m else None
    return int(n.group(1)) if n else None


def tail_rows(path, n=400):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()[-n:]
    for line in reversed(lines):
        try:
            yield json.loads(line)
        except Exception:
            continue


def claude_tokens(path):
    for o in tail_rows(path):
        if o.get("type") != "assistant":
            continue
        u = (o.get("message") or {}).get("usage")
        if isinstance(u, dict):
            return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return None


def codex_tokens(path):
    for o in tail_rows(path):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "event_msg" and p.get("type") == "token_count":
            u = ((p.get("info") or {}).get("last_token_usage") or {})
            if "input_tokens" in u:
                return int(u["input_tokens"])
    return None


def tokens(payload):
    cp = payload.get("codex_transcript_path")
    if cp and os.path.isfile(cp):
        return codex_tokens(cp)
    tp = payload.get("transcript_path")
    if tp and os.path.isfile(tp):
        return claude_tokens(tp)
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if payload.get("stop_hook_active") is True:
        return 0
    thread = os.environ.get("T3CODE_THREAD_ID", "").strip()
    if not thread:
        return 0
    try:
        n = tokens(payload)
    except Exception:
        return 0
    lim = limit()
    if lim is None:
        print(f"check_context_handoff：读不到《知识与记忆》M1 的阈值（{RULE_PAGE}），本轮不检测", file=sys.stderr)
        return 0
    if n is None or n <= lim:
        return 0
    key = payload.get("session_id") or payload.get("codex_transcript_path") or payload.get("transcript_path") or thread
    mark = Path(os.environ.get("SAI_HANDOFF_DIR") or Path.home() / ".cache/sai/handoff") / (hashlib.sha1(key.encode()).hexdigest()[:16] + ".json")
    if mark.exists():
        return 0
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(json.dumps({"thread": thread, "tokens": n, "session": key}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return 0
    print(json.dumps({"decision": "block", "reason": (
        f"⚠️ [会话接续] 当前上下文约 {n} token，超过 {lim}。按 M1 现在交接：\n"
        "1. 按交接格式写交接内容：任务与总步骤指针、已完成、进行中与下一步、待用户决定、关键文件与提交、"
        f"老线程编号（{thread}）。\n"
        "2. 调 t3_thread_launch 开新线程，交接内容作为首条消息，并写明：新会话读完确认能接着做后，"
        "先用 t3_thread_organize 归档老线程，再继续推进。\n"
        "3. 本会话停止推进，回复里给出新线程链接。\n"
        "规则源：《知识与记忆》M1，对策 C-5。")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
