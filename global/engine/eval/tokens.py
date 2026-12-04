"""eval 调模型的型号参数与 token 记账：behavior、skillrun、skilltrigger、closeday 共用（closeday搭建 O1、O4、O12）。

型号与推理强度取私有仓 personal/eval/配置.json（数值只在那里定）：
  claude_answer_model / claude_answer_effort：Claude 作答（行为题、真跑、触发题）和预检；
  claude_judge_model  / claude_judge_effort ：Claude 判卷。
没配的项不传参数，落到 CLI 缺省，记账时按实际返回的型号记。
记账：每次调用记一条 {t, role, client, model, in, cr, cw, out, cost}；
  in 为未缓存输入，cr 缓存读，cw 缓存写，out 输出；cost 为 Claude CLI 按 API 价算的美元（Codex 不给价，记 None）。
"""
import datetime, json, re, subprocess, threading
from pathlib import Path

LOCK = threading.Lock()
LOG = []  # 本进程的调用记录，脚本结束时写进汇总的 usage


def load_cfg(private):
    try:
        return json.loads((Path(private) / "personal/eval/配置.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def claude_args(cfg, role):
    """role：answer 或 judge。"""
    m, e = cfg.get(f"claude_{role}_model"), cfg.get(f"claude_{role}_effort")
    return (["--model", m] if m else []) + (["--effort", e] if e else [])


def _add(rec):
    with LOCK:
        LOG.append(rec)
    return rec


def _now():
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def from_claude(result: dict, role):
    """claude -p --output-format json 的结果对象，或 stream-json 的 type=result 事件；按 modelUsage 每个型号记一条。"""
    out = []
    for model, u in (result.get("modelUsage") or {}).items():
        out.append(_add({"t": _now(), "role": role, "client": "claude", "model": model,
                         "in": u.get("inputTokens", 0), "cr": u.get("cacheReadInputTokens", 0),
                         "cw": u.get("cacheCreationInputTokens", 0), "out": u.get("outputTokens", 0),
                         "cost": u.get("costUSD")}))
    return out


def from_claude_stream(stdout: str, role):
    for line in reversed(stdout.splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result":
            return from_claude(ev, role)
    return []


def from_codex_stream(stdout: str, role, model):
    """codex exec --json 的事件流：每个 turn.completed 带 usage；input_tokens 含缓存命中部分。"""
    t = {"in": 0, "cr": 0, "cw": 0, "out": 0}
    seen = False
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") != "turn.completed":
            continue
        u, seen = ev.get("usage") or {}, True
        cr = u.get("cached_input_tokens", 0)
        t["in"] += max(0, u.get("input_tokens", 0) - cr); t["cr"] += cr
        t["cw"] += u.get("cache_write_input_tokens", 0); t["out"] += u.get("output_tokens", 0)
    if not seen:
        return []
    return [_add({"t": _now(), "role": role, "client": "codex", "model": model or "codex 缺省", **t, "cost": None})]


def cli_version(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def minor(v):
    """只取主次版本（2.1.322 → 2.1）：补丁版几乎每天都发，按补丁版比会天天全量。"""
    m = re.search(r"(\d+)\.(\d+)", v or "")
    return f"{m.group(1)}.{m.group(2)}" if m else v


def env(cfg, codex_run, codex_cfg):
    """eval 环境：任何一项与上次完成的 closeday 不同，正跑就全量（选题口径见 closeday.select）。"""
    return {"claude_cli": minor(cli_version(["claude", "--version"])), "codex_cli": minor(cli_version([codex_run, "--version"])),
            "claude_answer": [cfg.get("claude_answer_model"), cfg.get("claude_answer_effort")],
            "claude_judge": [cfg.get("claude_judge_model"), cfg.get("claude_judge_effort")],
            "codex": [cfg.get("codex_model") or codex_cfg.get("model"), codex_cfg.get("model_reasoning_effort"), codex_cfg.get("service_tier")]}


def total(recs):
    t = {"calls": 0, "in": 0, "cr": 0, "cw": 0, "out": 0, "cost": 0.0, "cost_known": True}
    for r in recs:
        t["calls"] += 1
        for k in ("in", "cr", "cw", "out"):
            t[k] += r.get(k) or 0
        if r.get("cost") is None:
            t["cost_known"] = False
        else:
            t["cost"] += r["cost"]
    t["sum"] = t["in"] + t["cr"] + t["cw"] + t["out"]
    return t
