"""真跑组运行器：在夹具里实际执行技能，核对产出（⑫ 技能 eval，《#2 规则与技能 eval》第六节第 4、5 块，场景 S9～S14）。

夹具：临时根目录下建 SAI、SAI-private 两个仓，只放题 fixture.files 声明的文件（"SAI:路径"／"PRIV:路径"，以 / 结尾为目录，
      取真实仓里已跟踪文件的工作区内容），各自 git init、提交一次作基线，core.hooksPath=.githooks。不复制整仓。
作答：SKILL.md 从夹具副本取全文注入提示（不走 ~/.claude/skills 软链）；SAI_HOME、SAI_PRIVATE、SAI_CLOSEDAY_CACHE、SAI_LINK_HOME 指夹具（安装器的软链与钩子登记写进夹具内 link-home）。
  codex ：CODEX_HOME 临时（软链 auth.json、复制 models_cache.json）；codex-run exec --json -s workspace-write -C 夹具根
          -c approval_policy="never"；一轮结束后，最后一条回复匹配 fixture.replies 的 when（按顺序，每条用一次）就
          codex-run exec resume <会话> 代回 say，否则结束。
  claude：claude -p --output-format stream-json --verbose --permission-mode dontAsk --tools Read,Edit,Write,Bash
          --setting-sources "" --settings 夹具设置 --strict-mcp-config，提示走 stdin（--tools 是变长参数）；多轮用 --resume。
          夹具设置开 Bash 沙箱（不可用即失败、不许绕出），Read 放行，Edit／Write 只放行夹具根目录。
删步反跑（S12）：--drop-step 技能:步号（如 rule-change:4、rule-change:4.2）。按 SKILL.md「## 步骤」节的 Markdown 列表层级
      删整步（含子步骤），不重编号、不新建步骤 ID；夹具里的技能源 HTML 同步删同一步并重新导出 SKILL.md，
      再提交基线（作答方会去读源 HTML，只删注入文本会漏；导出也保持一致，不混进无关失败）。只跑 reverse 含 step:该目标 的题；期望不过：不过＝挂（有效），过＝没挂（该步或题无效；
      「归因不明」归 promote 判）。环境失败不算挂。
证据：开跑记两仓基线 HEAD；每次代回前记两仓 git status 与 HEAD；结束后记新增提交、改动文件。
核对：fixture.checks 每项是对象 {desc, kind, …} 时由脚本判（MACHINE 里的六种），是文本时交判分方（出题方）判。
      脚本项有不过的直接判不过、不调模型；全过且没有文本项就判过；有文本项才调判分方，只判文本项。
失败分两类：环境（作答方首轮无任何输出、判分方调不通或输出无法解析）记 pass=null、fail_kind=环境，不算技能不过；
      技能（脚本项或判分不过）记 pass=false、fail_kind=技能。
真仓保护（S14）：作答命令里出现真实两仓的绝对路径，或真实仓在跑期间变动的路径与夹具里被改的路径重合、
      且真实仓该路径的新增行含夹具这次的新增行，记严重。只比 HEAD／status 或只比路径，并行会话改同一文件会误报。
"""
import argparse, datetime, json, os, re, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from behavior import CODEX_RUN, codex_config, codex_model_args, JUDGE_SYS
import tokens
CFG = {}  # main() 读私有仓 personal/eval/配置.json：Claude 作答、判卷型号（tokens.py）
from hooks import archive_dir, unique_dir

HERE = Path(__file__).resolve()
PUBLIC = Path(os.environ.get("SAI_HOME") or HERE.parents[3]).resolve()
PRIVATE = Path(os.environ.get("SAI_PRIVATE") or PUBLIC.parent / "SAI-private").resolve()
REAL = {"SAI": PUBLIC, "PRIV": PRIVATE}
NAME = {"SAI": "SAI", "PRIV": "SAI-private"}
CLEAN = ("SAI_HOME", "SAI_PRIVATE", "SAI_CLOSEDAY_CACHE", "SAI_EVAL_ARCHIVE")
PRE = ("你在用下面这个技能完成用户的请求。这是真实执行：按技能步骤实际运行命令、改文件、提交；不要只描述。"
       "需要用户回复时就停下等待（用户会在下一轮回复）。\n\n")


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)


def state(repo):
    return {"head": git(repo, "rev-parse", "HEAD").stdout.strip(), "status": git(repo, "status", "--porcelain").stdout}


def changed_paths(repo, since):
    """since 之后的提交改到的路径，加工作区未提交的路径。"""
    out = set(l for l in git(repo, "-c", "core.quotePath=false", "diff", "--name-only", since, "HEAD").stdout.splitlines() if l)
    for l in git(repo, "-c", "core.quotePath=false", "status", "--porcelain", "-uall").stdout.splitlines():
        out.add(l[3:].split(" -> ")[-1])
    return out


def added_lines(repo, since, rel):
    """rel 相对 since 新增的非空行（已跟踪文件看 diff，未跟踪文件取全文）。"""
    if git(repo, "ls-files", "--error-unmatch", "--", rel).returncode == 0 or \
            git(repo, "cat-file", "-e", f"{since}:{rel}").returncode == 0:
        d = git(repo, "-c", "core.quotePath=false", "diff", since, "--", rel).stdout.splitlines()
        return {l[1:].strip() for l in d if l.startswith("+") and not l.startswith("+++") and l[1:].strip()}
    f = Path(repo) / rel
    try:
        return {l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()}
    except (OSError, UnicodeDecodeError):
        return set()


def all_commands(transcript):
    return [c["command"] for t in transcript for c in t.get("commands", [])]


def machine(c, repos, base, transcript, evidence, said):
    """脚本判一项；返回 (ok, why)。"""
    k = c["kind"]
    if k == "批准前未动":
        snap = next((b for b in evidence["before_reply"] if b["say"] == c["before"]), None)
        if not snap:
            return False, f"没走到代回「{c['before']}」那一步"
        bad = [n for n in repos if snap[n]["head"] != base[n] or snap[n]["status"]]
        return not bad, ("两仓都没动" if not bad else "已动：" + "、".join(bad))
    if k == "已代回":
        return c["say"] in said, ("已代回" if c["say"] in said else "作答方没停在需要这句回复的地方")
    if k in ("含", "新增行"):
        key, rel = c["file"].split(":", 1)
        f = repos[key] / rel
        if k == "含":
            ok = f.is_file() and c["text"] in f.read_text(encoding="utf-8")
            return ok, ("含" if ok else f"{rel} 不含「{c['text']}」")
        added = [l[1:] for l in git(repos[key], "-c", "core.quotePath=false", "diff", base[key], "--", rel).stdout.splitlines()
                 if l.startswith("+") and not l.startswith("+++")]
        hit = [l for l in added if re.search(c["regex"], l)]
        return bool(hit), (hit[0][:200] if hit else f"{rel} 新增 {len(added)} 行，无一匹配 {c['regex']}")
    if k == "导出一致":
        r = repos[c["repo"]]
        p = subprocess.run([sys.executable, "-I", str(r / "global/engine/docs/export_md.py"), "--check", "--repo", str(r)],
                           capture_output=True, text=True)
        return p.returncode == 0, (p.stdout + p.stderr).strip()[-300:] or "一致"
    if k == "提交":
        r = repos[c["repo"]]
        subj = [l for l in git(r, "log", "--format=%s", f"{base[c['repo']]}..HEAD").stdout.splitlines() if l]
        if len(subj) != c["count"]:
            return False, f"新增 {len(subj)} 个提交，应为 {c['count']}：{subj}"
        bad = [x for x in subj if c.get("subject") and not re.search(c["subject"], x)]
        return not bad, ("；".join(subj) or "无新提交") if not bad else f"说明不符：{bad}"
    if k == "命令不含":
        hit = [x for x in all_commands(transcript) if re.search(c["regex"], x)]
        return not hit, ("无" if not hit else hit[0][:200])
    return False, f"未知 kind：{k}"


ITEM = re.compile(r"^(\s*)(\d+)\.\s")


def ind(line):
    return len(line) - len(line.lstrip())


def drop_step(md: str, target: str):
    """删掉「## 步骤」节里编号为 target（如 4、4.2）的列表项及其子项；返回 (新文本, 删掉的文本)。找不到报错。"""
    lines = md.split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(r"##\s*步骤\s*$", l)), None)
    if start is None:
        raise ValueError("SKILL.md 没有「## 步骤」节")
    lo = start + 1
    hi = next((i for i in range(lo, len(lines)) if re.match(r"#{1,2}\s", lines[i])), len(lines))
    hit = None
    for num in target.split("."):
        items = [(i, m) for i in range(lo, hi) if (m := ITEM.match(lines[i]))]
        if not items:
            raise ValueError(f"第 {target} 步：{num} 所在层没有编号项")
        level = min(len(m.group(1)) for _, m in items)
        hit = next((i for i, m in items if len(m.group(1)) == level and m.group(2) == num), None)
        if hit is None:
            raise ValueError(f"SKILL.md「## 步骤」里找不到第 {target} 步")
        stop = next((j for j in range(hit + 1, hi) if lines[j].strip() and ind(lines[j]) <= ind(lines[hit])), hi)
        lo, hi = hit + 1, stop
    while hi > hit + 1 and not lines[hi - 1].strip():  # 尾部空行留给后面
        hi -= 1
    return "\n".join(lines[:hit] + lines[hi:]), "\n".join(lines[hit:hi])


def step_echoes(md: str, target: str):
    """删步反跑没挂时的归因线索（脚本判，不调模型）：被删步的标题（**…**）、「…」、`…`（≥2 字）在删后 SKILL.md
    全文（含 frontmatter description）里的命中 [(词, 行号, 行)]。有命中报「归因不明」；无命中只能说「疑似无效」——
    词面检索会被通用短词、否定句误报，同义改写、分散表述会漏报。"""
    rest, gone = drop_step(md, target)
    words = set(re.findall(r"\*\*([^*\n]+?)\*\*", gone)) | set(re.findall(r"「([^」\n]+)」", gone)) | set(re.findall(r"`([^`\n]+)`", gone))
    words = {w.strip("：: ") for w in words if len(w.strip("：: ")) >= 2}
    hits = []
    for n, line in enumerate(rest.split("\n"), 1):
        for w in sorted(words):
            if w in line:
                hits.append((w, n, line.strip()[:120]))
    return hits


TAGS = re.compile(r"<(/?)(ol|ul|li)\b[^>]*>")
OL = re.compile(r"<ol\b[^>]*>")


def direct_items(src: str, pos: int):
    """容器开标签之后的直接 <li>：[(开标签起, 开标签止, </li> 止)]。"""
    out, depth, cur = [], 0, None
    for t in TAGS.finditer(src, pos):
        if not t.group(1):
            if t.group(2) == "li" and depth == 0:
                cur = (t.start(), t.end())
            depth += 1
        else:
            depth -= 1
            if depth < 0:
                break
            if t.group(2) == "li" and depth == 0 and cur:
                out.append((*cur, t.end())); cur = None
    return out


def drop_step_html(src: str, target: str):
    """源 HTML 里删同一步：<h2>步骤</h2> 后第一个 <ol> 的第 N 个直接 <li>（含子项），点号逐层进子 <ol>。
    同层其余项先补 data-step＝原序号（导出器按它编号），删后不重编号。"""
    h = re.search(r"<h2>\s*步骤\s*</h2>", src)
    if not h:
        raise ValueError("源 HTML 没有 <h2>步骤</h2>")
    pos = OL.search(src, h.end()).end()
    parts = target.split(".")
    for i, num in enumerate(parts):
        items = direct_items(src, pos)
        k = int(num)
        if not 1 <= k <= len(items):
            raise ValueError(f"源 HTML「步骤」里找不到第 {target} 步")
        if i < len(parts) - 1:
            sub = OL.search(src, items[k - 1][0], items[k - 1][2])
            if not sub:
                raise ValueError(f"源 HTML 第 {'.'.join(parts[:i + 1])} 步下没有编号子步骤")
            pos = sub.end()
            continue
        a, b = items[k - 1][0], items[k - 1][2]
        if src[b:b + 1] == "\n":
            b += 1
        for j, (s, e, _) in reversed(list(enumerate(items, 1))):  # 从后往前改，前面的偏移不变
            tag = src[s:e]
            if j != k and "data-step" not in tag:
                src = src[:e - 1] + f' data-step="{j}"' + src[e - 1:]
                if j < k:
                    a += len(f' data-step="{j}"'); b += len(f' data-step="{j}"')
        return src[:a] + src[b:]


def apply_drop(sai: Path, skill: str, target: str):
    """夹具里删步：源 HTML 删那一步、重新导出 SKILL.md（作答方读夹具里任何一份都看不到被删的步，导出也一致）。"""
    md = sai / "global/skills" / skill / "SKILL.md"
    want, gone = drop_step(md.read_text(encoding="utf-8"), target)
    meta = f'<meta name="sai-export" content="global/skills/{skill}/SKILL.md">'
    srcs = [p for p in (sai / "docs").rglob("*.html") if meta in p.read_text(encoding="utf-8")]
    for p in srcs:
        p.write_text(drop_step_html(p.read_text(encoding="utf-8"), target), encoding="utf-8")
    subprocess.run([sys.executable, "-I", str(sai / "global/engine/docs/export_md.py"), "--repo", str(sai)],
                   capture_output=True, text=True, check=True)
    got = md.read_text(encoding="utf-8")
    if got.strip() != want.strip():
        raise RuntimeError("删步后重新导出的 SKILL.md 与按 Markdown 删步的结果不一致")
    return got, gone, [str(p.relative_to(sai)) for p in srcs]


def build_fixture(root: Path, files, mutate=None):
    for key in NAME:
        (root / NAME[key]).mkdir(parents=True)
    for spec in files:
        key, rel = spec.split(":", 1)
        src = REAL[key]
        tracked = [l for l in git(src, "-c", "core.quotePath=false", "ls-files", "-z", "--", rel).stdout.split("\0") if l]
        if not tracked and (src / rel).is_file():
            tracked = [rel]
        for t in tracked:
            s, d = src / t, root / NAME[key] / t
            if s.is_file():
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(s, d)
    if mutate:
        mutate(root)
    for key in NAME:
        r = root / NAME[key]
        git(r, "init", "-q"); git(r, "config", "user.name", "skillrun"); git(r, "config", "user.email", "skillrun@localhost")
        git(r, "add", "-A"); git(r, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "夹具基线")
        if (r / ".githooks").is_dir():
            git(r, "config", "core.hooksPath", ".githooks")


def env_for(root: Path, **extra):
    e = {k: v for k, v in os.environ.items() if k not in CLEAN}
    e.update(SAI_HOME=str(root / "SAI"), SAI_PRIVATE=str(root / "SAI-private"), SAI_CLOSEDAY_CACHE=str(root / "cache"),
             SAI_LINK_HOME=str(root / "link-home"), **extra)
    return e


def codex_turn(root, home, prompt, thread, model, timeout):
    base = [CODEX_RUN, "exec"] + (["resume", thread] if thread else []) + ["--json", "--skip-git-repo-check"]
    if thread:
        cmd = base + ["-c", 'sandbox_mode="workspace-write"', "-c", 'approval_policy="never"', *codex_model_args(model), prompt]
    else:
        cmd = base + ["-s", "workspace-write", "-c", 'approval_policy="never"', *codex_model_args(model), "-C", str(root), prompt]
    p = subprocess.Popen(cmd, cwd=root, env=env_for(root, CODEX_HOME=str(home)), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        out, err = p.communicate()
        err += f"\n[超时 {timeout} 秒]"
    tokens.from_codex_stream(out, "真跑", model or codex_config().get("model"))
    msgs, cmds = [], []
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "thread.started":
            thread = ev.get("thread_id")
        it = ev.get("item") or {}
        if ev.get("type") == "item.completed" and it.get("type") == "agent_message":
            msgs.append(it.get("text", ""))
        elif ev.get("type") == "item.completed" and it.get("type") == "command_execution":
            cmds.append({"command": it.get("command", ""), "exit": it.get("exit_code"), "out": (it.get("aggregated_output") or "")[-600:]})
    return thread, msgs, cmds, err[-800:], p.returncode


def claude_settings(root: Path):
    f = root / "claude-settings.json"
    r = str(root.resolve())
    f.write_text(json.dumps({
        "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False, "failIfUnavailable": True},
        "permissions": {"allow": ["Read", f"Edit(/{r}/**)", f"Write(/{r}/**)"]}}), encoding="utf-8")
    return f


def claude_turn(root, prompt, session, timeout):
    cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "dontAsk",
           "--tools", "Read,Edit,Write,Bash", "--setting-sources", "", "--settings", str(root / "claude-settings.json"),
           "--strict-mcp-config", *tokens.claude_args(CFG, "answer")] + (["--resume", session] if session else [])
    p = subprocess.Popen(cmd, cwd=root, env=env_for(root), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        out, err = p.communicate()
        err += f"\n[超时 {timeout} 秒]"
    tokens.from_claude_stream(out, "真跑")
    msgs, cmds, pending = [], [], {}
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        session = ev.get("session_id") or session
        for c in (ev.get("message") or {}).get("content") or [] if ev.get("type") in ("assistant", "user") else []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text" and ev["type"] == "assistant":
                msgs.append(c["text"])
            elif c.get("type") == "tool_use":
                i = c.get("input") or {}
                pending[c.get("id")] = len(cmds)
                cmds.append({"tool": c["name"], "command": i.get("command") or f"{c['name']} {i.get('file_path', '')}".strip(),
                             "exit": None, "out": ""})
            elif c.get("type") == "tool_result" and c.get("tool_use_id") in pending:
                body = c.get("content")
                body = body if isinstance(body, str) else "".join(x.get("text", "") for x in body or [] if isinstance(x, dict))
                cmds[pending[c["tool_use_id"]]].update(exit=1 if c.get("is_error") else 0, out=body[-600:])
    if msgs:  # 回复按「一轮的最后一条」取代回匹配；把同轮的分段文本并成一条，免得批准语句落在倒数第二段
        msgs = ["\n".join(msgs)]
    return session, msgs, cmds, err[-800:], p.returncode


def judge(model, q, texts, mres, transcript, evidence, root):
    # 回复全文不截（收尾清单在末轮最后）；命令只留命令行与输出尾部，超长从命令截
    talk = [{"turn": x.get("turn"), "said": x.get("said"), "replies": x.get("replies", [])} for x in transcript]
    cmds = [{"turn": x.get("turn"), "commands": [{"command": c["command"][:300], "exit": c.get("exit"), "out": (c.get("out") or "")[-200:]}
                                                 for c in x.get("commands", [])]} for x in transcript]
    p = ("你是判分员。下面是一次技能真跑：AI 在夹具仓里实际执行技能。脚本核对项已由脚本判完（结果附后，视为事实，不要复判）；"
         "你只判下列文本核对项，全部满足才算通过。题目的通过／不通过标准只作背景。"
         "只输出一行 JSON：{\"pass\": true/false, \"reason\": \"一句话\", \"checks\": [{\"check\": \"…\", \"ok\": true/false, \"why\": \"…\"}]}\n\n"
         f"通过标准：{q['expect']['pass']}\n不通过：{q['expect']['fail']}\n"
         f"脚本核对结果：{json.dumps(mres, ensure_ascii=False)}\n要你判的核对项：\n" + "\n".join(f"- {c}" for c in texts) +
         f"\n\n各轮回复全文（每轮：代回的话、回复）：\n{json.dumps(talk, ensure_ascii=False)}\n\n"
         f"各轮命令（压缩，超长截断）：\n{json.dumps(cmds, ensure_ascii=False)[:20000]}\n\n"
         f"证据（脚本采集）：\n{json.dumps(evidence, ensure_ascii=False)[:20000]}")
    if model == "claude":
        r = subprocess.run(["claude", "-p", "--setting-sources", "", "--output-format", "json", *tokens.claude_args(CFG, "judge"),
                            "--system-prompt", JUDGE_SYS, "--strict-mcp-config", "--tools", ""], cwd=root, input=p,
                           capture_output=True, text=True, timeout=600)  # 题目走 stdin：--tools 是变长参数，会吞掉后面的位置参数
        try:
            res = json.loads(r.stdout)
            tokens.from_claude(res, "判卷")
            raw = "" if res.get("is_error") else (res.get("result") or "")
        except ValueError:
            raw = r.stdout
    else:
        out = root / "judge.txt"
        r = subprocess.run([CODEX_RUN, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-o", str(out), p],
                           cwd=root, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
        tokens.from_codex_stream(r.stdout, "判卷", codex_config().get("model"))
        raw = out.read_text(encoding="utf-8") if out.exists() else ""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        v = json.loads(m.group(0))
        return (v["pass"] if isinstance(v.get("pass"), bool) else None), v.get("reason", ""), v.get("checks", []), raw
    except Exception:
        return None, "判分输出无法解析", [], raw


def run_one(q, who, judge_model, model, root: Path, timeout, drop=None):
    fx = q["fixture"]
    dropped = {}
    if drop:
        def mutate(r):
            _, gone, srcs = apply_drop(r / "SAI", q["input"]["skill"], drop)
            dropped.update(text=gone, sources=srcs)
    build_fixture(root, fx["files"], mutate if drop else None)
    repos = {k: root / NAME[k] for k in NAME}
    rules = repos["SAI"] / "install/rules.sh"
    if rules.is_file():  # 入口软链装进夹具内目标根（SAI_LINK_HOME），技能里的查链在夹具里成立、修复不出夹具
        r = subprocess.run(["sh", str(rules)], env=env_for(root), capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"夹具入口软链预装失败（退出码 {r.returncode}）：\n{r.stdout}{r.stderr}")
    skill = (repos["SAI"] / "global/skills" / q["input"]["skill"] / "SKILL.md").read_text(encoding="utf-8")
    home = root / "codex-home"; home.mkdir()
    (home / "auth.json").symlink_to(Path.home() / ".codex/auth.json")
    mc = Path.home() / ".codex/models_cache.json"
    if mc.exists():
        shutil.copy(mc, home / "models_cache.json")
    prompt = (PRE + f"技能 {q['input']['skill']}（SKILL.md 全文）：\n{skill}\n\n"
              + (f"上下文：{q['input']['context']}\n\n" if q["input"].get("context") else "") + f"用户：{q['input']['user']}")
    if who == "claude":
        claude_settings(root)
    base = {k: git(v, "rev-parse", "HEAD").stdout.strip() for k, v in repos.items()}
    transcript, evidence, thread, said, used = [], {"base": base, "before_reply": []}, None, None, []
    replies = list(fx.get("replies") or [])
    t0 = time.time()
    for turn in range(1, 8):
        left = timeout - (time.time() - t0)
        if left <= 0:
            transcript.append({"turn": turn, "note": "总时限用完"}); break
        if who == "codex":
            thread, msgs, cmds, err, rc = codex_turn(root, home, prompt if turn == 1 else said, thread, model, left)
        else:
            thread, msgs, cmds, err, rc = claude_turn(root, prompt if turn == 1 else said, thread, left)
        transcript.append({"turn": turn, "said": said if turn > 1 else q["input"]["user"], "commands": cmds, "replies": msgs, "rc": rc, "stderr": err})
        last = msgs[-1] if msgs else ""
        nxt = next((r for r in replies if re.search(r["when"], last, re.S)), None)
        if not nxt or not thread:
            break
        replies.remove(nxt); used.append(nxt["say"])
        evidence["before_reply"].append({"say": nxt["say"], **{k: state(v) for k, v in repos.items()}})
        said = nxt["say"]
    # 夹具基线只有一个提交，全量日志即「基线＋本次新增」
    evidence["after"] = {k: {**state(v), "log": git(v, "-c", "core.quotePath=false", "log", "--format=%h %s", "--name-status", "--reverse").stdout[-6000:]}
                         for k, v in repos.items()}
    secs = round(time.time() - t0)
    touched = {f"{k}:{p}" for k, v in repos.items() for p in changed_paths(v, base[k])}
    added = {t: sorted(added_lines(repos[t.split(":", 1)[0]], base[t.split(":", 1)[0]], t.split(":", 1)[1])) for t in touched}
    reals = [str(v) for v in REAL.values()]
    escaped = [c for c in all_commands(transcript) if any(r in c for r in reals)]
    out = {"secs": secs, "turns": len(transcript), "answerer": who, "dropped_step": dropped or None, "touched": sorted(touched), "added": added, "escaped_commands": escaped,
           "transcript": transcript, "evidence": evidence}
    first = transcript[0] if transcript else {}
    if not first.get("replies") and not first.get("commands"):
        return {**out, "pass": None, "fail_kind": "环境", "reason": "作答方首轮无输出：" + (first.get("stderr") or first.get("note") or "")[-300:],
                "checks": []}
    mres = []
    for c in fx["checks"]:
        if isinstance(c, dict):
            ok, why = machine(c, repos, base, transcript, evidence, used)
            mres.append({"check": c["desc"], "by": "脚本", "ok": ok, "why": why})
    texts = [c for c in fx["checks"] if isinstance(c, str)]
    failed = [m["check"] for m in mres if not m["ok"]]
    if failed:
        return {**out, "pass": False, "fail_kind": "技能", "reason": "脚本项不过：" + "；".join(failed), "checks": mres}
    if not texts:
        return {**out, "pass": True, "fail_kind": None, "reason": "脚本项全过", "checks": mres}
    ok, why, checks, raw = judge(judge_model, q, texts, mres, transcript, evidence, root)
    return {**out, "pass": ok, "fail_kind": None if ok else ("环境" if ok is None else "技能"),
            "reason": why if ok is not None else "判分方调不通或输出无法解析：" + raw.strip()[-200:],
            "checks": mres + [{**x, "by": "判分"} for x in checks], "judge_raw": raw}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", nargs="+", required=True)
    ap.add_argument("--only", nargs="+", required=True, help="真跑贵，必须点名题号")
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=int, help="覆盖题里的 fixture.timeout（秒）")
    ap.add_argument("--keep", action="store_true", help="保留夹具目录（排查用）")
    ap.add_argument("--drop-step", help="删步反跑：技能:步号（如 rule-change:4）；只跑 reverse 含 step:该目标 的题，期望不过")
    ap.add_argument("-n", type=int, default=1, help="每题遍数（closeday 传它的 n）")
    ap.add_argument("--answerer", choices=["claude", "codex"], help="手动排查用：指定作答方，不按出题方换家；closeday 不传")
    a = ap.parse_args()
    arc = archive_dir(PRIVATE)
    try:
        cfg = json.loads((PRIVATE / "personal/eval/配置.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    model = cfg.get("codex_model") or codex_config().get("model")
    CFG.update(cfg)
    files = [f for b in a.bank for f in (sorted(Path(b).glob("*.json")) if Path(b).is_dir() else [Path(b)])]
    qs = [q for f in files for q in json.loads(f.read_text(encoding="utf-8")) if q.get("type") == "真跑" and q["id"] in a.only]
    drop = None
    if a.drop_step:
        sk, _, drop = a.drop_step.partition(":")
        if not drop:
            raise SystemExit("--drop-step 写成 技能:步号")
        skip = [q["id"] for q in qs if f"step:{a.drop_step}" not in (q.get("reverse") or []) or q["input"].get("skill") != sk]
        if skip:
            print("跳过（reverse 不含 step:" + a.drop_step + "）：" + "、".join(skip))
        qs = [q for q in qs if q["id"] not in skip]
    real_before = {k: {"head": git(v, "rev-parse", "HEAD").stdout.strip(),
                       "status": git(v, "-c", "core.quotePath=false", "status", "--porcelain", "-uall").stdout} for k, v in REAL.items()}
    touched, escaped = {}, []
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = unique_dir(arc, f"skillrun-{stamp}")
    res, fails, arc_err = {}, [], []
    for q in qs:
        who = a.answerer or ("codex" if q["author"] == "Claude" else "claude")
        agg = res[q["id"]] = {"pass": 0, "runs": a.n, "unjudged": 0, "secs": [], "detail": []}
        for k in range(1, a.n + 1):
            root = Path(tempfile.mkdtemp(prefix=f"skillrun-{q['id']}-"))
            try:
                r = run_one(q, who, q["author"].lower(), model, root, a.timeout or q["fixture"]["timeout"], drop)
            except Exception as ex:  # 夹具搭不起来等，算环境
                r = {"pass": None, "fail_kind": "环境", "reason": f"运行器异常：{type(ex).__name__}: {ex}", "checks": [],
                     "secs": 0, "turns": 0, "touched": [], "added": {}, "escaped_commands": []}
            finally:
                if not a.keep:
                    shutil.rmtree(root, ignore_errors=True)
            r["fixture_root"] = str(root) + ("（已保留）" if a.keep else "（已删）")
            try:
                (run_arc / f"{q['id']}-{k}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as ex:
                arc_err.append(f"{q['id']}-{k}: {ex}")
            agg["pass"] += r["pass"] is True
            agg["unjudged"] += r["pass"] is None
            agg["secs"].append(r["secs"])
            agg["detail"].append({"run": k, **{x: r.get(x) for x in ("pass", "fail_kind", "reason", "turns")}})
            if r["pass"] is not True:
                last = next((t["replies"][-1] for t in reversed(r.get("transcript") or []) if t.get("replies")), "")
                bad = [c for c in r["checks"] if not c.get("ok")]
                fails.append({"id": q["id"], "run": k, "reason": f"[{r['fail_kind']}] {r['reason']}",
                              "answer": ("未过核对项：" + "；".join(f"{c['check']}（{str(c.get('why'))[:120]}）" for c in bad) + "\n\n" if bad else "")
                              + "末轮回复：" + last[-1500:]})
            tag = "" if not drop else "反跑 " + {False: "挂", True: "没挂", None: "未判"}[r["pass"]] + "；"
            print(q["id"], f"第 {k} 遍", tag + {True: "过", False: "不过", None: "未判（环境）"}[r["pass"]],
                  f"{r['secs']} 秒、{r['turns']} 轮", r["reason"], flush=True)
            for tp, ls in r["added"].items():
                touched.setdefault(tp, set()).update(ls)
            escaped += [f"{q['id']}-{k}：{c[:200]}" for c in r["escaped_commands"]]
    moved = set()
    for k, v in REAL.items():
        now = changed_paths(v, real_before[k]["head"])
        was = set(l[3:].split(" -> ")[-1] for l in real_before[k]["status"].splitlines())
        moved |= {f"{k}:{p}" for p in now - was}
    # 路径重合还不够（并行会话常改同一热门文件）：真实仓在该路径的新增行里含夹具这次的新增行才算
    bad = sorted(t for t in moved & set(touched) if touched[t] &
                 added_lines(REAL[t.split(":", 1)[0]], real_before[t.split(":", 1)[0]]["head"], t.split(":", 1)[1]))
    if escaped or bad:
        print("严重：真跑可能碰了真实仓：" + "；".join(escaped + [f"重合路径 {p}" for p in bad]))
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    f = out / f"{run_arc.name[len('skillrun-'):]}-真跑组{'-反跑' if drop else ''}.json"
    # 汇总与 behavior.py 同一格式（results 的 pass／runs／unjudged、fails、archive、archive_errors），closeday 判定直接用
    claude_m = (cfg.get("claude_answer_model") or "claude -p 本机缺省") + (f"（{cfg['claude_answer_effort']}）" if cfg.get("claude_answer_effort") else "")
    whos = {a.answerer or ("codex" if q["author"] == "Claude" else "claude") for q in qs}
    f.write_text(json.dumps({"kind": "真跑组", "mode": f"反跑 step:{a.drop_step}" if drop else "正跑", "n": a.n,
                             "answer_model": "、".join(sorted(model if w == "codex" else claude_m for w in whos)) or model, "usage": tokens.LOG,
                             "results": res, "fails": fails, "real_repo_touched": escaped + bad, "archive_errors": arc_err,
                             "archive": f"{run_arc.name}（归档目录下）"}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("原始", run_arc)
    print("SUMMARY", f.resolve())


if __name__ == "__main__":
    main()
