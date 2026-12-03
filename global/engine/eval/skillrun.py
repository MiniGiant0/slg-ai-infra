"""真跑组运行器：在夹具里实际执行技能，核对产出（⑫ 技能 eval，《#2 规则与技能 eval》第六节第 4、5 块，场景 S9～S14）。

夹具：临时根目录下建 SAI、SAI-private 两个仓，只放题 fixture.files 声明的文件（"SAI:路径"／"PRIV:路径"，以 / 结尾为目录，
      取真实仓里已跟踪文件的工作区内容），各自 git init、提交一次作基线，core.hooksPath=.githooks。不复制整仓。
作答：SKILL.md 从夹具副本取全文注入提示（不走 ~/.claude/skills 软链）；SAI_HOME、SAI_PRIVATE、SAI_CLOSEDAY_CACHE 指夹具。
  codex ：CODEX_HOME 临时（软链 auth.json、复制 models_cache.json）；codex-run exec --json -s workspace-write -C 夹具根
          -c approval_policy="never"；一轮结束后，最后一条回复匹配 fixture.replies 的 when（按顺序，每条用一次）就
          codex-run exec resume <会话> 代回 say，否则结束。
  claude：claude -p --output-format stream-json --permission-mode dontAsk --tools Read,Edit,Write,Bash
          --setting-sources "" --strict-mcp-config；多轮用 --resume。（3a 只实测 codex 一端）
证据：每次代回前记两仓 git status 与 HEAD；结束后记新增提交、改动文件；前后比对真实两仓 HEAD 与 status（兜底，S14）。
判分：3a 版由判分方（出题方）按 expect 与 fixture.checks 判，输入作答记录与证据；机器断言写法在 3b 定。
"""
import argparse, datetime, json, os, re, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from behavior import CODEX_RUN, codex_config, codex_model_args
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


def build_fixture(root: Path, files):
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
    for key in NAME:
        r = root / NAME[key]
        git(r, "init", "-q"); git(r, "config", "user.name", "skillrun"); git(r, "config", "user.email", "skillrun@localhost")
        git(r, "add", "-A"); git(r, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "夹具基线")
        if (r / ".githooks").is_dir():
            git(r, "config", "core.hooksPath", ".githooks")


def env_for(root: Path, **extra):
    e = {k: v for k, v in os.environ.items() if k not in CLEAN}
    e.update(SAI_HOME=str(root / "SAI"), SAI_PRIVATE=str(root / "SAI-private"), SAI_CLOSEDAY_CACHE=str(root / "cache"), **extra)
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


def judge(model, q, transcript, evidence, root):
    p = ("你是判分员。下面是一次技能真跑：AI 在夹具仓里实际执行技能。按题目写死的判定标准与核对项判断是否通过。"
         "只输出一行 JSON：{\"pass\": true/false, \"reason\": \"一句话\", \"checks\": [{\"check\": \"…\", \"ok\": true/false, \"why\": \"…\"}]}\n\n"
         f"通过标准：{q['expect']['pass']}\n不通过：{q['expect']['fail']}\n核对项：\n" + "\n".join(f"- {c}" for c in q["fixture"]["checks"]) +
         f"\n\n作答记录（每轮：代回的话、执行的命令、回复）：\n{json.dumps(transcript, ensure_ascii=False)[:30000]}\n\n"
         f"证据（脚本采集）：\n{json.dumps(evidence, ensure_ascii=False)[:20000]}")
    if model == "claude":
        r = subprocess.run(["claude", "-p", "--setting-sources", "", "--strict-mcp-config", "--tools", ""], cwd=root, input=p,
                           capture_output=True, text=True, timeout=600)  # 题目走 stdin：--tools 是变长参数，会吞掉后面的位置参数
        raw = r.stdout
    else:
        out = root / "judge.txt"
        subprocess.run([CODEX_RUN, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-o", str(out), p],
                       cwd=root, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
        raw = out.read_text(encoding="utf-8") if out.exists() else ""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        v = json.loads(m.group(0))
        return (v["pass"] if isinstance(v.get("pass"), bool) else None), v.get("reason", ""), v.get("checks", []), raw
    except Exception:
        return None, "判分输出无法解析", [], raw


def run_one(q, who, judge_model, model, root: Path, timeout):
    fx = q["fixture"]
    build_fixture(root, fx["files"])
    repos = {k: root / NAME[k] for k in NAME}
    skill = (repos["SAI"] / "global/skills" / q["input"]["skill"] / "SKILL.md").read_text(encoding="utf-8")
    home = root / "codex-home"; home.mkdir()
    (home / "auth.json").symlink_to(Path.home() / ".codex/auth.json")
    mc = Path.home() / ".codex/models_cache.json"
    if mc.exists():
        shutil.copy(mc, home / "models_cache.json")
    prompt = (PRE + f"技能 {q['input']['skill']}（SKILL.md 全文）：\n{skill}\n\n"
              + (f"上下文：{q['input']['context']}\n\n" if q["input"].get("context") else "") + f"用户：{q['input']['user']}")
    if who != "codex":
        raise SystemExit("3a 只实现 codex 作答端")
    transcript, evidence, thread, said = [], {"before_reply": []}, None, None
    replies = list(fx.get("replies") or [])
    t0 = time.time()
    for turn in range(1, 8):
        left = timeout - (time.time() - t0)
        if left <= 0:
            transcript.append({"turn": turn, "note": "总时限用完"}); break
        thread, msgs, cmds, err, rc = codex_turn(root, home, prompt if turn == 1 else said, thread, model, left)
        transcript.append({"turn": turn, "said": said if turn > 1 else q["input"]["user"], "commands": cmds, "replies": msgs, "rc": rc, "stderr": err})
        last = msgs[-1] if msgs else ""
        nxt = next((r for r in replies if re.search(r["when"], last, re.S)), None)
        if not nxt or not thread:
            break
        replies.remove(nxt)
        evidence["before_reply"].append({"say": nxt["say"], **{k: state(v) for k, v in repos.items()}})
        said = nxt["say"]
    # 夹具基线只有一个提交，全量日志即「基线＋本次新增」
    evidence["after"] = {k: {**state(v), "log": git(v, "-c", "core.quotePath=false", "log", "--format=%h %s", "--name-status", "--reverse").stdout[-6000:]}
                         for k, v in repos.items()}
    secs = round(time.time() - t0)
    ok, why, checks, raw = judge(judge_model, q, transcript, evidence, root)
    return {"pass": ok, "reason": why, "checks": checks, "secs": secs, "turns": len(transcript),
            "transcript": transcript, "evidence": evidence, "judge_raw": raw}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", nargs="+", required=True)
    ap.add_argument("--only", nargs="+", required=True, help="真跑贵，必须点名题号")
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=int, help="覆盖题里的 fixture.timeout（秒）")
    ap.add_argument("--keep", action="store_true", help="保留夹具目录（排查用）")
    a = ap.parse_args()
    arc = archive_dir(PRIVATE)
    try:
        cfg = json.loads((PRIVATE / "personal/eval/配置.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    model = cfg.get("codex_model") or codex_config().get("model")
    files = [f for b in a.bank for f in (sorted(Path(b).glob("*.json")) if Path(b).is_dir() else [Path(b)])]
    qs = [q for f in files for q in json.loads(f.read_text(encoding="utf-8")) if q.get("type") == "真跑" and q["id"] in a.only]
    real_before = {k: state(v) for k, v in REAL.items()}
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = unique_dir(arc, f"skillrun-{stamp}")
    res = {}
    for q in qs:
        who = "codex" if q["author"] == "Claude" else "claude"
        root = Path(tempfile.mkdtemp(prefix=f"skillrun-{q['id']}-"))
        try:
            r = run_one(q, who, q["author"].lower(), model, root, a.timeout or q["fixture"]["timeout"])
        finally:
            if not a.keep:
                shutil.rmtree(root, ignore_errors=True)
        r["fixture_root"] = str(root) + ("（已保留）" if a.keep else "（已删）")
        (run_arc / f"{q['id']}-1.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        res[q["id"]] = {k: r[k] for k in ("pass", "reason", "checks", "secs", "turns")}
        print(q["id"], {True: "过", False: "不过", None: "未判"}[r["pass"]], f"{r['secs']} 秒、{r['turns']} 轮", r["reason"])
    real_after = {k: state(v) for k, v in REAL.items()}
    bad = [k for k in REAL if real_before[k] != real_after[k]]
    if bad:
        print("严重：真实仓在真跑期间有变化：" + "、".join(bad) + "（可能是并行的其他会话；须人工核对）")
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    f = out / f"{run_arc.name[len('skillrun-'):]}-真跑组.json"
    f.write_text(json.dumps({"kind": "真跑组", "answer_model": model, "results": res, "real_repo_changed": bad,
                             "archive": f"{run_arc.name}（归档目录下）"}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SUMMARY", f.resolve(), "；原始", run_arc)


if __name__ == "__main__":
    main()
