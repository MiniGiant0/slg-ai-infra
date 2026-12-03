#!/usr/bin/env python3
"""
Stop hook: 最后一条回复以英文为主时打回，要求用中文重写。
规则源：SAI-private 全局偏好 P11
判定：去掉代码块、行内代码、链接地址后，英文单词数 ≥ 15 且多于中文字数 → 打回。
最后一条的取法（B-305，1124-2）：Stop 事件优先用输入自带的 last_assistant_message；取不到再读转录。
"""
import sys, json, re, os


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


def stop_message(payload):
    """Stop 输入自带的本轮最终回复 last_assistant_message（B-305，1124-2）：转录异步落盘，Stop 触发时常缺本轮最后一条。
    只在 hook_event_name＝Stop 且字段为非空字符串时返回它，否则返回空串（调用方回退读转录）。"""
    lm = payload.get("last_assistant_message")
    if payload.get("hook_event_name") == "Stop" and isinstance(lm, str) and lm.strip():
        return lm
    return ""


def is_mostly_english(text: str) -> bool:
    t = re.sub(r"```.*?```", "", text, flags=re.S)
    t = re.sub(r"`[^`]*`", "", t)
    t = re.sub(r"\]\([^)]*\)", "]", t)
    t = re.sub(r"https?://\S+", "", t)
    cjk = len(re.findall(r"[一-鿿]", t))
    words = len(re.findall(r"[A-Za-z]{2,}", t))
    return words >= 15 and words > cjk


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if payload.get("stop_hook_active") is True:
        return 0
    # B-305（1124-2）：Stop 输入自带本轮最终回复，优先用；取不到再读转录
    msg = stop_message(payload)
    if not msg:
        path = payload.get("transcript_path") or ""
        if not path or not os.path.isfile(path):
            return 0
        try:
            msg = last_text(path)
        except Exception:
            return 0
    if msg.strip() and is_mostly_english(msg):
        print(json.dumps({
            "decision": "block",
            "reason": "⚠️ [中文回复] 这条回复以英文为主。用中文重写（代码、命令、文件名、专有名词可保留原文）。规则源：SAI-private 全局偏好 P11。",
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
