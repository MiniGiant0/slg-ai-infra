"""真跑组运行器：在夹具里实际执行技能，核对产出（⑫ 技能 eval，《#2 规则与技能 eval》第六节第 4、5 块，场景 S9～S14）。

夹具：临时根目录下建 SAI、SAI-private 两个仓，只放题 fixture.files 声明的文件（"SAI:路径"／"PRIV:路径"，以 / 结尾为目录，
      取真实仓里已跟踪文件的工作区内容），各自 git init、提交一次作基线，core.hooksPath=.githooks。不复制整仓。
作答：SKILL.md 从夹具副本取全文注入提示（不走 ~/.claude/skills 软链）；SAI_HOME、SAI_PRIVATE、SAI_CLOSEDAY_CACHE 指夹具。
  codex ：CODEX_HOME 临时（软链 auth.json、复制 models_cache.json）；codex-run exec --json -s workspace-write -C 夹具根
          -c approval_policy="never"；一轮结束后，最后一条回复匹配 fixture.replies 的 when（按顺序，每条用一次）就
          codex-run exec resume <会话> 代回 say，否则结束。
  claude：claude -p --output-format stream-json --permission-mode dontAsk --tools Read,Edit,Write,Bash
          --setting-sources "" --strict-mcp-config；多轮用 --resume。（3a 只实测 codex 一端）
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


def judge(model, q, texts, mres, transcript, evidence, root):
    p = ("你是判分员。下面是一次技能真跑：AI 在夹具仓里实际执行技能。脚本核对项已由脚本判完（结果附后，视为事实，不要复判）；"
         "你只判下列文本核对项，全部满足才算通过。题目的通过／不通过标准只作背景。"
         "只输出一行 JSON：{\"pass\": true/false, \"reason\": \"一句话\", \"checks\": [{\"check\": \"…\", \"ok\": true/false, \"why\": \"…\"}]}\n\n"
         f"通过标准：{q['expect']['pass']}\n不通过：{q['expect']['fail']}\n"
         f"脚本核对结果：{json.dumps(mres, ensure_ascii=False)}\n要你判的核对项：\n" + "\n".join(f"- {c}" for c in texts) +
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
    base = {k: git(v, "rev-parse", "HEAD").stdout.strip() for k, v in repos.items()}
    transcript, evidence, thread, said, used = [], {"base": base, "before_reply": []}, None, None, []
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
    out = {"secs": secs, "turns": len(transcript), "touched": sorted(touched), "added": added, "escaped_commands": escaped,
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
    a = ap.parse_args()
    arc = archive_dir(PRIVATE)
    try:
        cfg = json.loads((PRIVATE / "personal/eval/配置.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    model = cfg.get("codex_model") or codex_config().get("model")
    files = [f for b in a.bank for f in (sorted(Path(b).glob("*.json")) if Path(b).is_dir() else [Path(b)])]
    qs = [q for f in files for q in json.loads(f.read_text(encoding="utf-8")) if q.get("type") == "真跑" and q["id"] in a.only]
    real_before = {k: {"head": git(v, "rev-parse", "HEAD").stdout.strip(),
                       "status": git(v, "-c", "core.quotePath=false", "status", "--porcelain", "-uall").stdout} for k, v in REAL.items()}
    touched, escaped = {}, []
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = unique_dir(arc, f"skillrun-{stamp}")
    res = {}
    for q in qs:
        who = "codex" if q["author"] == "Claude" else "claude"
        root = Path(tempfile.mkdtemp(prefix=f"skillrun-{q['id']}-"))
        try:
            r = run_one(q, who, q["author"].lower(), model, root, a.timeout or q["fixture"]["timeout"])
        except Exception as ex:  # 夹具搭不起来等，算环境
            r = {"pass": None, "fail_kind": "环境", "reason": f"运行器异常：{type(ex).__name__}: {ex}", "checks": [],
                 "secs": 0, "turns": 0, "touched": [], "added": {}, "escaped_commands": []}
        finally:
            if not a.keep:
                shutil.rmtree(root, ignore_errors=True)
        r["fixture_root"] = str(root) + ("（已保留）" if a.keep else "（已删）")
        (run_arc / f"{q['id']}-1.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        res[q["id"]] = {k: r[k] for k in ("pass", "fail_kind", "reason", "checks", "secs", "turns")}
        print(q["id"], {True: "过", False: "不过", None: "未判（环境）"}[r["pass"]], f"{r['secs']} 秒、{r['turns']} 轮", r["reason"])
        for t, ls in r["added"].items():
            touched.setdefault(t, set()).update(ls)
        escaped += [f"{q['id']}：{c[:200]}" for c in r["escaped_commands"]]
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
    f = out / f"{run_arc.name[len('skillrun-'):]}-真跑组.json"
    f.write_text(json.dumps({"kind": "真跑组", "answer_model": model, "results": res, "real_repo_touched": escaped + bad,
                             "archive": f"{run_arc.name}（归档目录下）"}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SUMMARY", f.resolve(), "；原始", run_arc)


if __name__ == "__main__":
    main()
