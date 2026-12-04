#!/usr/bin/env python3
"""
Stop hook: 检测 Claude 最后一条响应是否列选项但缺「回复N」编号格式；结尾没有「回复1」也打回（2026-11-08）。
三段格式（对策 C-1，纠错台账 E-20261204-03）：段间缺分隔线（行内只有 ---）、开头结论超过一句、
结论里带文件路径／文件后缀／提交号／行号，都打回。代码块里的内容不算；台账编号、规则 ID、题号不算细节。
违反 → 输出 {"decision":"block","reason":...} 让 Claude 重写。
规则源：SAI-private 全局偏好 P12（第③段）
最后一条的取法：Stop 事件优先用输入自带的 last_assistant_message（转录异步落盘，钩子触发时常缺本轮最后一条）；
取不到再读转录；有字段时不因转录缺失而放行。

项目声明（本钩子不认任何项目概念，放行只来自项目自己的声明）：会话 cwd 所在 git 工作树根的
.agent-rules/response_format.json；工作树里没有这个文件时找同一仓库的主工作树。文件读不了或字段不合格＝没有声明，照严格查。
  skip_when_env：{变量: 值}，全部相等时整段不查（给程序读输出的会话）；
  next_step_tails：[{pattern, scope, not_an_option}]，命中只免「结尾缺下一步选项」一支，「列了选项却没用回复N」照查；
    scope＝last_para（去代码块后的最后一段）或 tail400（原文结尾 400 字，可在代码块里）；
    not_an_option＝true 时这句里的「回复N」不算选项编号。
"""
import sys, json, re, os, subprocess

CONFIG = os.path.join(".agent-rules", "response_format.json")
SCOPES = ("last_para", "tail400")


def _git(cwd, *args):
    try:
        p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=5)
    except Exception:
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def _config_path(cwd):
    """当前工作树根下的声明文件；没有再找主工作树（git common dir 的上级）。都没有返回空串。"""
    if not cwd or not os.path.isdir(cwd):
        return ""
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return ""
    roots = [top]
    common = _git(cwd, "rev-parse", "--git-common-dir")
    if common:
        common = os.path.normpath(os.path.join(cwd, common))
        if os.path.basename(common) == ".git":
            roots.append(os.path.dirname(common))
    for root in roots:
        path = os.path.join(root, CONFIG)
        if os.path.isfile(path):
            return path
    return ""


def project_config(cwd):
    """读项目声明并校验；读不了或任一字段不合格返回 None（照严格查）。"""
    path = _config_path(cwd)
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        env = data.get("skip_when_env", {})
        tails = data.get("next_step_tails", [])
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            return None
        if not isinstance(tails, list):
            return None
        out = []
        for t in tails:
            if not isinstance(t, dict) or not isinstance(t.get("pattern"), str) or t.get("scope") not in SCOPES:
                return None
            out.append((re.compile(t["pattern"]), t["scope"], t.get("not_an_option") is True))
        return {"env": env, "tails": out}
    except Exception:
        return None


def stop_message(payload):
    """Stop 输入自带的本轮最终回复 last_assistant_message：转录异步落盘，Stop 触发时常缺本轮最后一条。
    只在 hook_event_name＝Stop 且字段为非空字符串时返回它，否则返回空串（调用方回退读转录）。"""
    lm = payload.get("last_assistant_message")
    if payload.get("hook_event_name") == "Stop" and isinstance(lm, str) and lm.strip():
        return lm
    return ""


DETAIL = re.compile(
    r"(?:~|\.{1,2})?/[\w\-.]+/[\w\-./]*"                                    # 路径
    r"|\b[\w\-]+\.(?:py|html|md|jsonl?|sh|js|ts|cs|ya?ml|toml|txt)\b"          # 文件名
    r"|\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b"                    # 提交号
    r"|\w:\d+\b")                                                             # 行号


def format_problem(text):
    """三段格式（P12）：返回第一处问题的说明；合格返回空串。text 已去掉代码块。"""
    segs = re.split(r"(?m)^[ \t]*-{3,}[ \t]*$", text)
    if len(segs) < 2:
        return "段间缺分隔线：结论、展开、下一步之间要用单独一行 --- 分开"
    if len(segs) == 2:  # 只有一条分隔线：后段只能是下一步（回复N）；还有正文就是展开和下一步挤在一段
        rest = [ln for ln in segs[1].splitlines() if ln.strip()]
        if any(not re.match(r"\s*(?:[-*]\s*|\d+[.、]\s*)?\**\s*回复\s*\d", ln) for ln in rest) and any(re.match(r"\s*(?:[-*]\s*|\d+[.、]\s*)?\**\s*回复\s*\d", ln) for ln in rest):
            return "展开与下一步之间缺分隔线：有展开时三段之间要两条 --- 分隔线"
    lines = [ln for ln in segs[0].strip().splitlines() if ln.strip()]
    lines = [ln for ln in lines if not re.fullmatch(r"\s*(?:#+\s*)?\**\s*[^\s。！？!?*]{1,6}\s*\**\s*[:：]?\s*", ln)]  # 「**结论**」这类标签行不算
    head = re.sub(r"[*_`#>]", "", " ".join(ln.strip() for ln in lines)).strip()
    n = len(re.findall(r"[。！？!?](?=.)", head)) + (1 if head else 0)
    if len(lines) > 1 or n > 1:
        return "开头结论超过一句：第一条分隔线之前只写一句话结论"
    m = DETAIL.search(head)
    if m:
        return f"结论里带了不影响决策的细节「{m.group(0)}」：删掉不影响决定的细节；必要的定位信息才放展开"
    return ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    # 避免无限循环
    if payload.get("stop_hook_active") is True:
        return 0

    config = project_config(payload.get("cwd") or os.getcwd())
    if config and config["env"] and all(os.environ.get(k) == v for k, v in config["env"].items()):
        return 0
    tails = config["tails"] if config else []

    # Stop 输入自带本轮最终回复，优先用；取不到再读转录
    last_msg = stop_message(payload)
    transcript_path = payload.get("transcript_path") or ""
    if not last_msg and (not transcript_path or not os.path.isfile(transcript_path)):
        return 0

    # 找最后一条 assistant 消息的 text（限读取 200 行尾部避免大文件慢）；已取到字段时不读
    try:
        lines = []
        if not last_msg:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        for line in reversed(lines[-200:]):
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if obj.get("type") != "assistant":
                continue
            msg = obj.get("message") or {}
            content = msg.get("content") or []
            texts = [
                c.get("text", "")
                for c in content
                if isinstance(c, dict) and c.get("type") == "text"
            ]
            if texts:
                last_msg = "\n".join(texts)
                break
    except Exception:
        return 0

    if not last_msg.strip():
        return 0

    # 项目声明的结尾（next_step_tails）只免「结尾缺下一步选项」一支；列了选项却没有「回复N」编号的照拦。
    raw_tail = last_msg.strip()[-400:]

    # 2026-10-23：代码块里的内容（Codex 指令、命令）不算选项
    last_msg = re.sub(r"```.*?```", "", last_msg, flags=re.S)
    paras = [p for p in re.split(r"\n\s*\n", last_msg.strip()) if p.strip()]
    last_para = paras[-1] if paras else ""
    tail_ok = any(rx.search(last_para if scope == "last_para" else raw_tail) for rx, scope, _ in tails)
    numbered_text = last_msg
    for rx, _, not_option in tails:
        if not_option:
            numbered_text = rx.sub("", numbered_text)
    decision_cue = bool(re.search(r"你定|你选|要你定|选哪|拍板|请选择|还是.{0,20}[？?]", last_msg))

    # 检测 1：含选项提问语义
    option_signals = 0
    # "还是" 出现 ≥ 2 次（"X 还是 Y 还是 Z"）
    if len(re.findall(r"还是", last_msg)) >= 2:
        option_signals += 1
    # "或者" 出现 ≥ 2 次
    if len(re.findall(r"或者", last_msg)) >= 2:
        option_signals += 1
    # "方案 [A-Z]" 出现 ≥ 2 次（"方案 A: ... 方案 B: ..."）
    if len(re.findall(r"方案[ ]?[A-Z]", last_msg)) >= 2:
        option_signals += 1
    # "option [A-Z]" 出现 ≥ 2 次
    if len(re.findall(r"option[ ]?[A-Z]", last_msg, re.IGNORECASE)) >= 2:
        option_signals += 1
    # "要么...要么" 模式
    if re.search(r"要么.*要么", last_msg):
        option_signals += 1
    # 行首数字编号 "1." "2." 出现 ≥ 2 次
    # 2026-10-23：说明性步骤编号不算，要同时有「你定」类问句
    if decision_cue and len(re.findall(r"(?m)^\s*[0-9]\.\s+\S", last_msg)) >= 2:
        option_signals += 1

    has_options = option_signals > 0

    # 检测 2：是否用「回复N」格式
    has_numbered = bool(re.search(r"回复[1-9]", numbered_text))

    # 违规判定
    if has_options and not has_numbered:
        out = {
            "decision": "block",
            "reason": (
                "⚠️ P0 规则违反 [回复结构规范]：当前响应列了选项让用户拍板，"
                "但没用「回复1/回复2/回复3」编号格式。\n\n"
                "立刻重写当前响应，把所有选项改成 `回复1: ... 回复2: ... 回复3: ...` 编号格式"
                "（不要用纯数字 `1./2.`、不要用 `方案 A/B/C`、不要用无序列表 / 自然语言并列）。\n\n"
                "规则源：SAI-private 全局偏好 P12（第③段）"
            ),
        }
        print(json.dumps(out, ensure_ascii=False))
    elif not has_numbered and not tail_ok:
        # 2026-11-08（1108-4，用户回复1）：每次停下都在等用户，结尾必须给下一步选项
        reason = (
            "⚠️ 结尾缺下一步选项：每次停下等用户，回复最后都要用「回复1／回复2」给下一步，"
            "回复1 为建议（继续、关闭、建任务等）。立刻在当前回复末尾补上，正文不用重写。\n\n"
            "规则源：SAI-private 全局偏好 P12（第③段）"
        )
        out = {"decision": "block", "reason": reason}
        print(json.dumps(out, ensure_ascii=False))
    else:
        problem = format_problem(last_msg)
        if problem:
            reason = ("⚠️ 回复格式不合格：" + problem + "。改好整条回复再停。\n\n"
                      "规则源：SAI-private 全局偏好 P12（三段格式）")
            print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))

    return 0


if __name__ == "__main__":
    sys.exit(main())
