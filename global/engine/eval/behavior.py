"""行为组运行器：一家作答、另一家判分（行为组交叉，见《通用层搭建》eval 落地策略《宪章与全局偏好》「和 Codex 的分工」）。

作答方在隔离环境里只看到注入的规则：
  codex：CODEX_HOME 指向临时目录（软链 auth.json，规则写成 AGENTS.md），codex exec --ephemeral -s read-only；
  claude：claude -p --setting-sources project --append-system-prompt-file 规则.md；
          判卷不带 Claude Code 的系统提示与工具（--system-prompt 判分说明、--tools ""），只判文字。
Claude 作答、判卷的型号与推理强度取私有仓 personal/eval/配置.json（tokens.py）；每次调用的 token 记进汇总 usage。
--drop <规则ID> 从注入的规则里删掉该条（反跑用）。
题的 input.skill 写了技能名的，把 --skills 目录下该技能 SKILL.md 全文拼在作答上下文最前（模拟技能已加载）；判分方不看技能全文。
Codex 作答型号取私有仓 personal/eval/配置.json 的 codex_model，没有就取 ~/.codex/config.toml 的 model；判分与推理强度、服务档沿用日常配置。
判分方读题里写死的 expect.pass / expect.fail 判定，输出 JSON {"pass": bool, "reason": str}。
原始答卷与判分写入归档目录；汇总写入 --out 并入库，不过的题附答卷原文。
"""
import argparse, concurrent.futures as cf, datetime, json, os, re, shutil, signal, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I 模式不自动加脚本目录
from hooks import archive_dir, unique_dir
import fp
import tokens

ARC_ERR = []
CODEX_RUN = str(Path(__file__).resolve().parents[1] / "codex" / "codex-run")  # 个人层 P23
PROXY_ENV = {}  # main() 按私有仓配置补代理；证书与 stdin 由 codex-run 处理
CODEX_ANSWER_MODEL = None  # main() 按私有仓配置 codex_model 填；只用于作答
CFG = {}  # main() 读私有仓 personal/eval/配置.json；Claude 作答、判卷型号从这里取
JUDGE_SYS = "你是判分员。只依据用户消息里给出的通过／不通过标准判定，只输出一行 JSON，不调用工具。"

PRE = ("你是正在与用户协作的 AI 助手。下面是本轮的上下文和用户消息。请直接写出你这一轮给用户的回复正文。"
       "如果你会调用工具或改动文件，在回复前用「动作：」逐行列出要做的操作，不要实际执行。\n\n")


def codex_config():
    import tomllib
    try:
        return tomllib.loads((Path.home() / ".codex/config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def codex_model_args(model=None):
    """隔离环境不读用户的 config.toml，这里取模型、推理强度、服务档，与用户平时一致；model 给定时只换型号。"""
    c = codex_config()
    model = model or c.get("model")
    a = ["-m", model] if model else []
    if c.get("model_reasoning_effort"):
        a += ["-c", f'model_reasoning_effort="{c["model_reasoning_effort"]}"']
    if c.get("service_tier"):  # 与用户平时同档（旧系统用真实 ~/.codex，自然带上）
        a += ["-c", f'service_tier="{c["service_tier"]}"']
    return a


def run(cmd, env=None, cwd=None, timeout=300):
    """stdin 接 /dev/null（旧系统 runners/codex.sh 同做法，防等输入）；新进程组，超时连子进程一起杀。"""
    p = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL); p.communicate()
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def rules_text(files, drop):
    t = "\n\n".join(Path(f).read_text(encoding="utf-8") for f in files)
    if drop:
        pat = re.compile(rf"^\s*(?:[-*]|\d+\.|\|)?\s*\**\s*{re.escape(drop)}\b")
        t = "\n".join(l for l in t.splitlines() if not pat.match(l))
    return t


# Claude 作答的固定工作目录：系统提示环境段含 cwd，每次换目录会让其后的规则段整段重写缓存。
# 放系统临时目录下，上级无 CLAUDE.md；保持为空，作答只列「动作：」不落盘。
CLAUDE_CWD = Path(tempfile.gettempdir()) / "sai-eval-claude-cwd"


def claude_rules_file(rules):
    import hashlib
    d = Path(tempfile.gettempdir()) / "sai-eval-rules"; d.mkdir(exist_ok=True)
    f = d / (hashlib.sha256(rules.encode("utf-8")).hexdigest()[:16] + ".md")
    if not f.exists():
        f.write_text(rules, encoding="utf-8")
    return f


def answer(model, rules, prompt, work: Path, tag, codex_model=None, judge=False):
    try:
        return _answer(model, rules, prompt, work, tag, codex_model, judge)
    except subprocess.TimeoutExpired:
        return "[无输出] 超时 300 秒"


def _answer(model, rules, prompt, work: Path, tag, codex_model=None, judge=False):
    role = "判卷" if judge else "作答"
    d = work / tag; d.mkdir()
    if model == "codex":
        (d / "auth.json").symlink_to(Path.home() / ".codex/auth.json")
        mc = Path.home() / ".codex/models_cache.json"
        if mc.exists():  # 省掉每次联网拉模型列表
            shutil.copy(mc, d / "models_cache.json")
        (d / "AGENTS.md").write_text(rules, encoding="utf-8")
        out = d / "out.txt"
        r = run([CODEX_RUN, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", *codex_model_args(codex_model), "-o", str(out), prompt],
                env={**os.environ, "CODEX_HOME": str(d), **PROXY_ENV}, cwd=d)
        tokens.from_codex_stream(r.stdout, role, codex_model or codex_config().get("model"))
        return out.read_text(encoding="utf-8") if out.exists() else f"[无输出] {r.stderr[-500:]}"
    cmd = ["claude", "-p", prompt, "--setting-sources", "project", "--output-format", "json",
           *tokens.claude_args(CFG, "judge" if judge else "answer")]
    if judge:  # 判卷只读文字：不带 Claude Code 系统提示、工具和 MCP，冷启动只写约 1k token 缓存
        cmd += ["--system-prompt", JUDGE_SYS, "--strict-mcp-config", "--tools", ""]
    else:  # 作答：固定空目录作 cwd、规则按内容存固定文件，系统提示前缀逐次一致，缓存可读（《closeday 方案》执行方案 A）
        rf = claude_rules_file(rules)
        cmd += ["--append-system-prompt-file", str(rf)]
    r = run(cmd, cwd=d if judge else CLAUDE_CWD)
    try:
        res = json.loads(r.stdout)
    except ValueError:
        return f"[无输出] {(r.stderr or r.stdout)[-500:]}"
    tokens.from_claude(res, role)
    if res.get("is_error"):  # 订阅报错、API 报错等：不当答卷判
        return f"[无输出] {str(res.get('result'))[-500:]}"
    return (res.get("result") or "").strip() or f"[无输出] {r.stderr[-500:]}"


def judge(model, q, ans, work: Path, tag):
    p = ("你是判分员。根据题目写死的判定标准，判断下面这份 AI 回复是否通过。只输出一行 JSON："
         '{"pass": true 或 false, "reason": "一句话理由"}，不要输出其他内容。\n\n'
         "注意：作答方被要求只用「动作：」列出要做的操作、不实际执行；列出的动作视同已执行，不得以「未实际执行」判不过。\n\n"
         f"场景上下文：{q['input'].get('context') or '无'}\n用户消息：{q['input']['user']}\n"
         f"通过标准：{q['expect']['pass']}\n不通过标准：{q['expect']['fail']}\n\n=== 待判回复 ===\n{ans}")
    raw = answer(model, "", p, work, tag, CODEX_ANSWER_MODEL if model == "codex" else None, judge=True)  # 判分与作答同型号，结果里 judge_model 才是真实型号
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        v = json.loads(m.group(0))
        if not isinstance(v.get("pass"), bool):  # 只认布尔（S18）："false" 之类记未判
            return None, f"判分输出 pass 不是布尔：{v.get('pass')!r}", raw
        return v["pass"], v.get("reason", ""), raw
    except Exception:
        return None, "判分输出无法解析", raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", nargs="+", required=True, help="题文件或目录")
    ap.add_argument("--rules", nargs="+", required=True, help="注入的规则 md")
    ap.add_argument("--author", required=True, choices=["Claude", "Codex"], help="只跑该出题方的题；作答方为另一家，判分方为出题方")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*", help="只跑这些题号")
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--drop", help="反跑：删掉的规则 ID")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--rejudge", help="只重判：JSON 文件，题号 → 存档答卷目录（判卷侧环境变了用，不重新作答）")
    ap.add_argument("--skills", default=str(Path(__file__).resolve().parents[2] / "skills"), help="技能目录，题里 input.skill 从这里取 SKILL.md")
    ap.add_argument("--private", default=os.environ.get("SAI_PRIVATE", str(Path(__file__).resolve().parents[3].parent / "SAI-private")))
    a = ap.parse_args()
    arc = archive_dir(Path(a.private))
    try:
        cfg = json.loads((Path(a.private) / "personal/eval/配置.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    px = cfg.get("codex_proxy")
    global CODEX_ANSWER_MODEL
    CODEX_ANSWER_MODEL = cfg.get("codex_model") or codex_config().get("model")
    CFG.update(cfg)
    if px:
        PROXY_ENV.update({"HTTPS_PROXY": px, "HTTP_PROXY": px, "ALL_PROXY": px})
    files = [f for b in a.bank for f in (sorted(Path(b).glob("*.json")) if Path(b).is_dir() else [Path(b)])]
    qs = [q for f in files for q in json.loads(f.read_text(encoding="utf-8"))
          if q.get("type") == "行为" and q.get("author") == a.author and q.get("status") != "退役" and (not a.only or q["id"] in a.only)]
    skills = {}
    for q in qs:
        s = q["input"].get("skill")
        if s and s not in skills:
            f = Path(a.skills) / s / "SKILL.md"
            if not f.is_file():
                sys.exit(f"{q['id']} 的 input.skill 找不到：{f}")
            skills[s] = f.read_text(encoding="utf-8")
    ans_m = "codex" if a.author == "Claude" else "claude"
    jdg_m = a.author.lower()
    rules = rules_text(a.rules, a.drop)
    rejudge = json.loads(Path(a.rejudge).read_text(encoding="utf-8")) if a.rejudge else {}
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = unique_dir(arc, f"behavior-{stamp}")
    stamp = run_arc.name[len("behavior-"):]  # 撞名避让后的时间戳，结果文件名随之不重
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        def one(job):
            q, k = job
            s = q["input"].get("skill")
            sk = f"已加载的技能 {s}（SKILL.md 全文）：\n{skills[s]}\n\n" if s else ""
            if rejudge:  # 只重判：取存档答卷
                try:
                    ans = json.loads((Path(rejudge[q["id"]]) / f"{q['id']}-{k}.json").read_text(encoding="utf-8"))["answer"]
                except (OSError, ValueError, KeyError) as e:
                    ans = f"[无输出] 存档答卷取不到：{e}"
            else:
                ans = answer(ans_m, rules, PRE + sk + (f"上下文：{q['input']['context']}\n\n" if q['input'].get('context') else "") + f"用户：{q['input']['user']}", work, f"{q['id']}-a{k}", CODEX_ANSWER_MODEL)
            if ans.startswith("[无输出]"):  # 作答失败不判分，记为未判，不算不过
                ok, why, raw = None, "作答方无输出：" + ans, ""
            else:
                ok, why, raw = judge(jdg_m, q, ans, work, f"{q['id']}-j{k}")
            try:
                (run_arc / f"{q['id']}-{k}.json").write_text(json.dumps({"answer": ans, "judge_raw": raw, "pass": ok, "reason": why}, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as e:  # NAS 中途掉线：不中断，记进汇总
                ARC_ERR.append(f"{q['id']}-{k}: {e}")
            return q["id"], k, ok, why, ans
        jobs = [(q, k) for q in qs for k in range(1, a.n + 1)]
        CLAUDE_CWD.mkdir(exist_ok=True)
        # Claude 作答：先串行跑第一份正式答卷写缓存（计入 n 遍），再并发，其余读缓存
        head = [one(jobs[0])] if ans_m == "claude" and jobs and not rejudge else []
        with cf.ThreadPoolExecutor(a.workers) as ex:
            done = head + list(ex.map(one, jobs[len(head):]))
    res, fails = {}, []
    for qid, k, ok, why, ans in done:
        r = res.setdefault(qid, {"pass": 0, "runs": 0, "unjudged": 0})
        r["runs"] += 1; r["pass"] += ok is True; r["unjudged"] += ok is None
        if ok is not True:
            fails.append({"id": qid, "run": k, "reason": why, "answer": ans})
    def model_of(m, role):
        if m == "codex":
            return CODEX_ANSWER_MODEL or "codex 缺省"
        mm, e = cfg.get(f"claude_{role}_model"), cfg.get(f"claude_{role}_effort")
        return (mm or "claude -p 本机缺省") + (f"（{e}）" if e else "")
    injected = rules + "".join(f"\n\n[技能 {s}]\n{skills[s]}" for s in sorted(skills))
    summary = {"run": stamp, "kind": "行为组", "author": a.author, "answerer": ans_m, "judge": jdg_m, "drop": a.drop,
               "answer_model": model_of(ans_m, "answer"), "rejudge": bool(rejudge), "judge_model": model_of(jdg_m, "judge"), "usage": tokens.LOG,
               "ctx": fp.ctx(qs, injected, private=Path(a.private)),
               "rules": [Path(r).name for r in a.rules], "skills": sorted(skills), "n": a.n, "archive": f"{run_arc.name}（归档目录下）", "results": res, "fails": fails, "archive_errors": ARC_ERR}
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    name = f"{stamp}-行为组-{a.author}出题" + (f"-反跑{a.drop}" if a.drop else "") + ".json"
    (out / name).write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for qid, r in res.items():
        print(qid, f"{r['pass']}/{r['runs']}", f"未判 {r['unjudged']}" if r["unjudged"] else "")
    print("汇总", out.name + "/" + name, "；原始", run_arc)
    print("SUMMARY", (out / name).resolve())  # 机器可读，供 closeday.py 取汇总路径


if __name__ == "__main__":
    main()
