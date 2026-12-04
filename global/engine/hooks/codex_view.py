#!/usr/bin/env python3
"""Codex → Claude 形状转换（用户 2026-11-27 批准，1127-16）。只用标准库，模型通用、不依赖任何项目。

谁用：
- run.py --client codex（同目录）：Codex 里的用户级钩子（Claude 格式脚本）经这里转换输入、转回输出。
- 项目的 Codex 转接从这里引用同一套函数（一个事实一个所有者）。

入（官方 https://learn.chatgpt.com/docs/hooks.md，2026-11-10 读）：stdin JSON 含 session_id、transcript_path、cwd、hook_event_name、
  model、turn_id；PreToolUse/PostToolUse 有 tool_name、tool_use_id、tool_input（Bash 与 apply_patch 都用 tool_input.command，
  apply_patch 的路径在补丁正文「*** Add/Update/Delete File: <路径>」「*** Move to: <路径>」）；UserPromptSubmit 有 prompt；
  Stop 有 stop_hook_active、last_assistant_message；SessionStart 有 source。
出：ask：Codex PreToolUse 不支持 permissionDecision:"ask"（官方：解析但不支持，按钩子失败放行），故按拦处理（退出码 2＋stderr），
  理由前标 ASK_PREFIX；deny 同样转退出码 2。Stop 退出码 0 时 stdout 只能是 JSON 或空（官方），纯文本转成 systemMessage。

转录：官方写明 transcript_path 的格式「不是稳定接口」。本机实物（~/.codex/sessions/…/rollout-*.jsonl）每行 {type, payload}；
  只用 type=="event_msg" 且 payload.type=="item_completed" 的 UserMessage／AgentMessage（content[].text）、
  CommandExecution（command 数组，末项为 shell -lc 的命令串）、FileChange（status completed 且 stdout 以 Success. 开头），
  以及 payload.type=="token_count" 的 info.last_token_usage.input_tokens。拼成 Claude 形状的临时转录交给 Claude 格式的检查。
  转录读不了或格式变了：派生字段为空，相关检查放行；last_reply 优先用 Stop 的 last_assistant_message。
账本：项目转接在 PreToolUse(apply_patch) 把路径记进临时目录 codex_gate_ledger_<会话>.jsonl（按 tool_use_id 去重），
  路径与读法在这里；账本只证明尝试、不证明写入，claude_view 不把它当改文件记录。
"""
import json
import os
import re
import tempfile

ASK_PREFIX = "（Codex 钩子不支持「交用户确认」，按拦处理）"
PATCH_PATH = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)


# —— 输入 ——

def patch_paths(patch, cwd):
    """apply_patch 补丁正文 → 绝对路径（按出现顺序去重）与是否全是新增文件。"""
    paths, adds_only = [], True
    for m in PATCH_PATH.finditer(patch or ""):
        kind, p = m.group(1), m.group(2) or m.group(3)
        if kind != "Add":
            adds_only = False
        p = os.path.normpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(p)))
        if p not in paths:
            paths.append(p)
    return paths, adds_only


def shell_command(c):
    """Codex 的命令可能是字符串，也可能是 argv 数组（["/bin/zsh","-lc","<命令>"]）；取命令串。"""
    if isinstance(c, list):
        if len(c) >= 3 and c[-2] in ("-lc", "-c"):
            return str(c[-1])
        return " ".join(str(x) for x in c)
    return str(c or "")


def tool_view(payload):
    """Codex 工具名与入参 → (中立工具名, 路径列表, 命令)。工具名沿用 Claude／Codex 共用名。"""
    name = payload.get("tool_name") or ""
    ti = payload.get("tool_input")
    ti = ti if isinstance(ti, dict) else {}
    cwd = payload.get("cwd") or ""
    if name == "apply_patch":
        paths, adds_only = patch_paths(ti.get("command") or ti.get("patch") or ti.get("input") or "", cwd)
        return ("Write" if adds_only and paths else "Edit"), paths, ""
    if name == "Bash":
        return "Bash", [], shell_command(ti.get("command") if "command" in ti else ti.get("cmd"))
    if name == "spawn_agent":   # 官方：spawn_agent 也匹配 Agent
        return "Agent", [], ""
    fp = ti.get("file_path") or ""
    return name, ([fp] if fp else []), ""


def ledger_path(sid):
    return os.path.join(tempfile.gettempdir(), "codex_gate_ledger_" + re.sub(r"\W", "_", sid or "x") + ".jsonl")


def read_ledger(sid):
    out, seen = [], set()
    try:
        lines = open(ledger_path(sid), encoding="utf-8").read().splitlines()
    except OSError:
        return out
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        key = r.get("id") or ln
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def rollout_records(tp):
    """Codex 转录 → [(turn_id, 角色, 内容)]：("user", 文本)、("assistant", 文本)、("bash", (命令, aggregated_output, exit_code))、
    ("filechange", 绝对路径)、("usage", input_tokens)。"""
    recs = []
    if not tp or not os.path.isfile(tp):
        return recs
    try:
        f = open(tp, encoding="utf-8", errors="ignore")
    except OSError:
        return recs
    with f:
        for ln in f:
            if '"item_completed"' not in ln and '"token_count"' not in ln:
                continue
            try:
                o = json.loads(ln)
            except ValueError:
                continue
            p = o.get("payload") if isinstance(o, dict) else None
            if o.get("type") != "event_msg" or not isinstance(p, dict):
                continue
            if p.get("type") == "token_count":
                u = ((p.get("info") or {}).get("last_token_usage") or {}).get("input_tokens")
                if isinstance(u, int):
                    recs.append((None, "usage", u))
                continue
            it = p.get("item") or {}
            t, turn_id = it.get("type"), p.get("turn_id")
            if t in ("UserMessage", "AgentMessage"):
                txt = "\n".join(c.get("text", "") for c in it.get("content") or [] if isinstance(c, dict) and c.get("text"))
                if txt:
                    recs.append((turn_id, "user" if t == "UserMessage" else "assistant", txt))
            elif t == "CommandExecution":
                recs.append((turn_id, "bash", (shell_command(it.get("command")), str(it.get("aggregated_output") or ""), it.get("exit_code"))))
            elif t == "FileChange" and it.get("status") == "completed" and (it.get("stdout") or "").startswith("Success."):
                changes = it.get("changes")
                if isinstance(changes, dict):
                    for path in changes:
                        if isinstance(path, str) and os.path.isabs(path):
                            recs.append((turn_id, "filechange", path))
    return recs


def claude_view(tp, sid, last_msg=None):
    """拼 Claude 形状的转录（user 字符串消息、assistant 的 text／tool_use 块、usage），写进临时文件，返回路径（调用方负责删）。
    账本只证明尝试，不能证明写入成功，不拼进转录。"""
    recs = rollout_records(tp)
    lines, usage, last_text, nbash = [], None, None, 0

    def asst(blocks):
        msg = {"role": "assistant", "content": blocks}
        if usage is not None:
            msg["usage"] = {"input_tokens": usage}
        lines.append({"type": "assistant", "message": msg})

    for _turn_id, kind, val in recs:
        if kind == "usage":
            usage = val
        elif kind == "user":
            lines.append({"type": "user", "message": {"role": "user", "content": val}})
        elif kind == "assistant":
            asst([{"type": "text", "text": val}])
            last_text = val
        elif kind == "filechange":
            asst([{"type": "tool_use", "id": "filechange", "name": "Edit", "input": {"file_path": val}}])
        else:
            cmd, output, rc = val
            nbash += 1
            tid = "bash%d" % nbash
            asst([{"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}])
            lines.append({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": output, "is_error": str(rc) not in ("0", "None", "")}]}})
    if last_msg and last_msg != last_text:
        asst([{"type": "text", "text": last_msg}])
    fd, path = tempfile.mkstemp(prefix="codex_gate_view_", suffix=".jsonl")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for x in lines:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    return path


def to_claude_payload(payload, view):
    """Codex 输入 → Claude 形状的输入（给 Claude 格式的钩子脚本与项目内核）；返回 (输入, 路径列表)。"""
    tool, paths, cmd = tool_view(payload)
    ti = {}
    if tool == "Bash":
        ti["command"] = cmd
    elif paths:
        ti["file_path"] = paths[0]
    raw_ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    for k in ("description", "prompt"):
        if raw_ti.get(k):
            ti[k] = raw_ti[k]
    if raw_ti.get("agent_type"):
        ti["subagent_type"] = raw_ti["agent_type"]
    out = {k: payload[k] for k in ("session_id", "cwd", "hook_event_name", "prompt", "stop_hook_active", "source")
           if k in payload}
    out.update(tool_name=tool, tool_input=ti, transcript_path=view)
    if payload.get("transcript_path"):
        out["codex_transcript_path"] = payload["transcript_path"]  # 原始 Codex 转录：读 token_count 等 Claude 视图里没有的事件（M1）
    return out, paths


# —— 输出 ——

def last_json(out):
    for line in reversed([x for x in (out or "").splitlines() if x.strip()]):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def to_codex_output(event, out, err, code):
    """Claude 格式脚本的 (stdout, stderr, 退出码) → Codex 规则的 (stdout, stderr, 退出码)。
    同形部分原样透传（退出码 2＋stderr、Stop decision:block、additionalContext、systemMessage）；
    permissionDecision ask／deny → 退出码 2＋stderr；Stop 纯文本 → systemMessage JSON。"""
    obj = last_json(out)
    hso = (obj.get("hookSpecificOutput") or {}) if isinstance(obj, dict) else {}
    if hso.get("permissionDecision") in ("ask", "deny"):
        reason = hso.get("permissionDecisionReason", "")
        return "", (ASK_PREFIX if hso["permissionDecision"] == "ask" else "") + reason + "\n", 2
    if (out or "").strip() and obj is None and event == "Stop":
        out = json.dumps({"systemMessage": out.strip()}, ensure_ascii=False) + "\n"
    return out, err, code
