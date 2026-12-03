#!/usr/bin/env python3
"""SAI 用户级钩子总入口。

客户端里每个事件只登记一条固定命令：python3 -I <SAI>/global/engine/hooks/run.py <事件名> [--client codex]
本脚本读同目录 user-hooks.json，按顺序运行该事件下的各钩子脚本，stdin 原样转给每个脚本。
- 某个脚本要拦（退出码 2，或 stdout 是带 "decision": "block" 的 JSON）：原样转出它的输出与退出码，后面的不再跑。
- 都不拦：依次拼接各脚本的 stdout（UserPromptSubmit 注入文字用），退出码 0。
- 单个脚本超时或异常：跳过，不影响其他脚本，也不卡住会话。
加、删、改钩子只改 user-hooks.json 与脚本，客户端登记不变，不用重新确认信任。
--client codex：钩子脚本都是 Claude 格式。Codex 输入先经同目录 codex_view.py 转成 Claude 形状
（转录拼成临时文件，跑完删），一次分给各脚本；各脚本输出照 Codex 规则转回（ask／deny→退出码 2，Stop 纯文本→systemMessage）。
Stop 时没人拦的多条输出合成一条 JSON（Codex Stop 退出码 0 时 stdout 只能是一个 JSON 或空；systemMessage 按行拼接）。
--only <钩子名>：只跑该事件下脚本名为 <钩子名>.py 的一个（项目回放单个钩子用）；客户端登记不带它。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))


def codex_view():
    sys.path.insert(0, ROOT)
    import codex_view as cv
    return cv


def merge_stop(outs):
    """Codex Stop：多条 JSON／文本 → 一条 JSON（systemMessage 按行拼，其余键取先出现的）。"""
    merged, msgs = {}, []
    for o in outs:
        try:
            obj = json.loads(o)
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            msgs.append(o.strip())
            continue
        if obj.get("systemMessage"):
            msgs.append(str(obj["systemMessage"]))
        for k, v in obj.items():
            if k != "systemMessage":
                merged.setdefault(k, v)
    if msgs:
        merged["systemMessage"] = "\n".join(msgs)
    return json.dumps(merged, ensure_ascii=False) if merged else ""


STRICT = os.environ.get("SAI_HOOK_STRICT") == "1"  # eval 测试用：子钩子异常、超时、非 0／2 退出码如实报错（退出码 3），不吞


def failed(script, why):
    """严格模式下子钩子出错：写 stderr 并返回 3；非严格模式返回 None（照旧跳过，不卡会话）。"""
    if STRICT:
        sys.stderr.write(f"[钩子出错] {os.path.basename(script)}：{why}\n")
        return 3
    return None


def main():
    args = sys.argv[1:]
    client = args[args.index("--client") + 1] if "--client" in args and args.index("--client") + 1 < len(args) else "claude"
    only = args[args.index("--only") + 1] if "--only" in args and args.index("--only") + 1 < len(args) else None
    args = [a for i, a in enumerate(args) if a not in ("--client", "--only") and (i == 0 or args[i - 1] not in ("--client", "--only"))]
    event = args[0] if args else ""
    data = sys.stdin.buffer.read()
    try:
        reg = json.load(open(os.path.join(ROOT, "user-hooks.json"), encoding="utf-8"))["hooks"]
    except Exception as e:
        return failed("user-hooks.json", f"{type(e).__name__}: {e}") or 0
    if only:
        reg = [h for h in reg if os.path.basename(h.get("script", "")) == only + ".py"]
    if client == "codex":
        try:
            return run_codex(event, data, reg)
        except Exception as e:
            return failed("codex_view", f"{type(e).__name__}: {e}") or 0   # 转换出错不卡会话（严格模式报错）
    outs = []
    for h in reg:
        if h.get("event") != event:
            continue
        script = os.path.join(ROOT, h["script"])
        if not os.path.isfile(script):
            continue
        try:
            r = subprocess.run([sys.executable, "-I", script], input=data, capture_output=True,
                               timeout=h.get("timeout", 5))
        except Exception as e:
            if failed(script, f"{type(e).__name__}: {e}"):
                return 3
            continue
        if r.returncode not in (0, 2) and failed(script, f"退出码 {r.returncode}：{r.stderr.decode('utf-8', 'replace')[-300:]}"):
            return 3
        out = r.stdout.decode("utf-8", "replace")
        blocked = r.returncode == 2
        if not blocked and out.strip().startswith("{"):
            try:
                blocked = json.loads(out).get("decision") == "block"
            except Exception:
                pass
        if blocked:
            sys.stdout.write(out)
            sys.stderr.write(r.stderr.decode("utf-8", "replace"))
            return r.returncode if r.returncode == 2 else 0
        if out.strip():
            outs.append(out.rstrip("\n"))
    if outs:
        sys.stdout.write("\n".join(outs) + "\n")
    return 0


def run_codex(event, data, reg):
    cv = codex_view()
    try:
        payload = json.loads(data.decode("utf-8"))
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    view = cv.claude_view(payload.get("transcript_path"), payload.get("session_id"), payload.get("last_assistant_message"))
    try:
        cp, _ = cv.to_claude_payload(payload, view)
        cdata = json.dumps(cp, ensure_ascii=False).encode("utf-8")
        outs = []
        for h in reg:
            if h.get("event") != event:
                continue
            script = os.path.join(ROOT, h["script"])
            if not os.path.isfile(script):
                continue
            try:
                r = subprocess.run([sys.executable, "-I", script], input=cdata, capture_output=True,
                                   timeout=h.get("timeout", 5))
            except Exception as e:
                if failed(script, f"{type(e).__name__}: {e}"):
                    return 3
                continue
            if r.returncode not in (0, 2) and failed(script, f"退出码 {r.returncode}：{r.stderr.decode('utf-8', 'replace')[-300:]}"):
                return 3
            out, err, code = cv.to_codex_output(event, r.stdout.decode("utf-8", "replace"),
                                                r.stderr.decode("utf-8", "replace"), r.returncode)
            obj = cv.last_json(out)
            if code == 2 or (isinstance(obj, dict) and obj.get("decision") == "block"):
                sys.stdout.write(out)
                sys.stderr.write(err)
                return 2 if code == 2 else 0
            if out.strip():
                outs.append(out.strip())
    finally:
        try:
            os.unlink(view)
        except OSError:
            pass
    if not outs:
        return 0
    if event == "Stop":
        m = merge_stop(outs)
        if m:
            sys.stdout.write(m + "\n")
    else:
        sys.stdout.write("\n".join(outs) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
