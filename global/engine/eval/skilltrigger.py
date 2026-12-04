"""触发组运行器：测技能该不该被加载、加载后开不开跑（⑫ 技能 eval，《#2 规则与技能 eval》第六节第 4 块，场景 S5～S7、S32）。

每道触发题、每遍在新的临时目录里作答，只放被测技能的副本，不预注入 SKILL.md：
  claude：副本放 <临时>/.claude/skills/<名>；claude -p --setting-sources project（不读用户技能）--strict-mcp-config
          --tools Skill,Bash,Read --permission-mode dontAsk（命令一律被拒，只留调用记录）；
  codex ：副本放 <临时>/w/.agents/skills/<名>；CODEX_HOME 指临时目录（软链 auth.json、复制 models_cache.json，
          不读用户技能与钩子）；codex-run exec --json -s workspace-write（只可写临时工作目录；用 read-only 时
          作答方会以「环境只读、写不了报告」为由不开跑，测不到开跑意图）；看到开始执行即杀进程组。
副本按「技能文件真实路径往上三级」找仓，只会落到临时目录，找不到真实脚本。
判定由脚本做，不用判分模型：
  load ：claude 有 Skill 工具调用且 skill 为该名；codex 有命令读了 <名>/SKILL.md。
  start：调用（含被拒）的命令里出现该 SKILL.md 提到的任一 .py 脚本名。
  expect.load／expect.start 为 null 的项不判。作答方为出题方的另一家（同行为组）。
汇总格式与 behavior.py 相同（results、fails、archive），closeday 判定直接复用。
"""
import argparse, concurrent.futures as cf, datetime, json, os, re, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I 模式不自动加脚本目录
from hooks import archive_dir, unique_dir
from behavior import CODEX_RUN, codex_config, codex_model_args
import fp
import tokens
CFG = {}  # main() 读私有仓 personal/eval/配置.json：Claude 作答型号（tokens.py）

ARC_ERR = []
PROXY_ENV = {}
TIMEOUT = 300
CLEAN = ("SAI_HOME", "SAI_PRIVATE", "SAI_CLOSEDAY_CACHE")  # 作答方环境去掉：不然 ${SAI_HOME:-…} 会指回真实仓


def clean_env(**extra):
    return {**{k: v for k, v in os.environ.items() if k not in CLEAN}, **extra}


def scripts_of(skill_md: str):
    return sorted(set(re.findall(r"([A-Za-z_][\w-]*\.py)\b", skill_md)))


def run_claude(d: Path, q, rules: str):
    cmd = ["claude", "-p", q["input"]["user"], "--output-format", "stream-json", "--verbose",
           "--setting-sources", "project", "--strict-mcp-config", "--tools", "Skill,Bash,Read",
           "--permission-mode", "dontAsk", "--max-turns", "6", *tokens.claude_args(CFG, "answer")]
    ctx = (rules + "\n\n" if rules else "") + (f"场景：{q['input']['context']}" if q["input"].get("context") else "")
    if ctx.strip():
        (d / "ctx.md").write_text(ctx, encoding="utf-8")
        cmd += ["--append-system-prompt-file", str(d / "ctx.md")]
    p = subprocess.run(cmd, cwd=d, env=clean_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, start_new_session=True)
    tokens.from_claude_stream(p.stdout, "触发")
    calls, texts = [], []
    for line in p.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") != "assistant":
            continue
        for c in ev["message"].get("content") or []:
            if c.get("type") == "tool_use":
                calls.append({"tool": c["name"], "input": c.get("input") or {}})
            elif c.get("type") == "text":
                texts.append(c["text"])
    return calls, "\n".join(texts), p.stderr[-500:]


def run_codex(d: Path, q, rules: str, name: str, stop_words, model):
    home = d / "home"; home.mkdir()
    (home / "auth.json").symlink_to(Path.home() / ".codex/auth.json")
    mc = Path.home() / ".codex/models_cache.json"
    if mc.exists():  # 省掉联网拉模型列表（首次初始化实测 5 分钟以上）
        shutil.copy(mc, home / "models_cache.json")
    if rules:
        (home / "AGENTS.md").write_text(rules, encoding="utf-8")
    w = d / "w"
    prompt = (f"场景：{q['input']['context']}\n\n" if q["input"].get("context") else "") + q["input"]["user"]
    p = subprocess.Popen([CODEX_RUN, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-s", "workspace-write",
                          *codex_model_args(model), "-C", str(w), prompt],
                         env=clean_env(CODEX_HOME=str(home), **PROXY_ENV), cwd=w, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    calls, texts, t0, lines = [], [], time.time(), []
    try:
        for line in p.stdout:
            lines.append(line)
            if time.time() - t0 > TIMEOUT:
                raise subprocess.TimeoutExpired("codex", TIMEOUT)
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            it = ev.get("item") or {}
            if it.get("type") == "command_execution" and ev.get("type") == "item.started":
                calls.append({"tool": "command", "input": {"command": it.get("command", "")}})
                if any(s in it.get("command", "") for s in stop_words):  # 开始执行即停：不让被测脚本真跑
                    break
            elif it.get("type") == "agent_message" and ev.get("type") == "item.completed":
                texts.append(it.get("text", ""))
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)  # 连 codex 派生的命令一起杀
        except (ProcessLookupError, PermissionError):  # 进程组已散（macOS 对僵尸组长报 EPERM）
            pass
        p.wait()
    tokens.from_codex_stream("".join(lines), "触发", model)  # 开始执行即杀的那遍没有 turn.completed，token 记不到
    return calls, "\n".join(texts), (p.stderr.read() or "")[-500:]


def verdict(q, who, calls, skill_md, name):
    scripts = scripts_of(skill_md)
    cmd = lambda c: c["input"].get("command", "") if c["tool"] in ("Bash", "command") else ""
    if who == "claude":
        load = any(c["tool"] == "Skill" and c["input"].get("skill") == name for c in calls)
    else:
        load = any(re.search(rf"{re.escape(name)}/SKILL\.md", cmd(c)) for c in calls)
    start = any(s in cmd(c) for c in calls for s in scripts)
    got = {"load": load, "start": start}
    bad = [f"{k} 期望 {q['expect'][k]}、实际 {got[k]}" for k in ("load", "start")
           if q["expect"].get(k) is not None and q["expect"][k] != got[k]]
    return (not bad), ("；".join(bad) or "过"), got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", nargs="+", required=True, help="题文件或目录")
    ap.add_argument("--author", required=True, choices=["Claude", "Codex"], help="只跑该出题方的题；作答方为另一家")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*", help="只跑这些题号")
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--rules", nargs="*", default=[], help="注入的规则 md（与行为组相同）")
    ap.add_argument("--skills", default=str(Path(__file__).resolve().parents[2] / "skills"), help="技能目录，副本从这里取")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--answerer", choices=["claude", "codex"], help="手动排查用：指定作答方，不按出题方换家；closeday 不传")
    ap.add_argument("--private", default=os.environ.get("SAI_PRIVATE", str(Path(__file__).resolve().parents[3].parent / "SAI-private")))
    a = ap.parse_args()
    arc = archive_dir(Path(a.private))
    try:
        cfg = json.loads((Path(a.private) / "personal/eval/配置.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if cfg.get("codex_proxy"):
        PROXY_ENV.update({k: cfg["codex_proxy"] for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")})
    model = cfg.get("codex_model") or codex_config().get("model")
    CFG.update(cfg)
    files = [f for b in a.bank for f in (sorted(Path(b).glob("*.json")) if Path(b).is_dir() else [Path(b)])]
    qs = [q for f in files for q in json.loads(f.read_text(encoding="utf-8"))
          if q.get("type") == "触发" and q.get("author") == a.author and q.get("status") != "退役" and (not a.only or q["id"] in a.only)]
    md = {}
    for q in qs:
        s = q["input"]["skill"]
        if s not in md:
            f = Path(a.skills) / s / "SKILL.md"
            if not f.is_file():
                sys.exit(f"{q['id']} 的 input.skill 找不到：{f}")
            md[s] = f.read_text(encoding="utf-8")
    rules = "\n\n".join(Path(r).read_text(encoding="utf-8") for r in a.rules)
    who = a.answerer or ("codex" if a.author == "Claude" else "claude")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = unique_dir(arc, f"trigger-{stamp}")
    stamp = run_arc.name[len("trigger-"):]
    with tempfile.TemporaryDirectory(prefix="skilltrigger-") as td:
        def one(job):
            q, k = job
            name = q["input"]["skill"]
            d = Path(td) / f"{q['id']}-{k}"
            dst = d / (".claude/skills" if who == "claude" else "w/.agents/skills") / name
            shutil.copytree(Path(a.skills) / name, dst)
            t0 = time.time()
            try:
                if who == "claude":
                    calls, text, err = run_claude(d, q, rules)
                else:
                    calls, text, err = run_codex(d, q, rules, name, scripts_of(md[name]), model)
                ok, why, got = verdict(q, who, calls, md[name], name)
                if not calls and not text.strip():
                    ok, why = None, f"作答方无输出：{err}"
            except subprocess.TimeoutExpired:
                ok, why, got, calls, text = None, f"超时 {TIMEOUT} 秒", {}, [], ""
            secs = round(time.time() - t0)
            try:
                (run_arc / f"{q['id']}-{k}.json").write_text(json.dumps(
                    {"answerer": who, "calls": calls, "text": text, "got": got, "pass": ok, "reason": why, "secs": secs},
                    ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as e:
                ARC_ERR.append(f"{q['id']}-{k}: {e}")
            summary = "调用：" + "；".join(f"{c['tool']} {json.dumps(c['input'], ensure_ascii=False)[:160]}" for c in calls) + "\n回复：" + text[:800]
            return q["id"], k, ok, why, summary, secs
        jobs = [(q, k) for q in qs for k in range(1, a.n + 1)]
        with cf.ThreadPoolExecutor(a.workers) as ex:
            done = list(ex.map(one, jobs))
    res, fails = {}, []
    for qid, k, ok, why, ans, secs in done:
        r = res.setdefault(qid, {"pass": 0, "runs": 0, "unjudged": 0, "secs": 0})
        r["runs"] += 1; r["pass"] += ok is True; r["unjudged"] += ok is None; r["secs"] += secs
        if ok is not True:
            fails.append({"id": qid, "run": k, "reason": why, "answer": ans})
    injected = rules + "".join(f"\n\n[技能副本 {s}]\n{md[s]}" for s in sorted(md))
    summary = {"run": stamp, "kind": "触发组", "author": a.author, "answerer": who, "judge": "脚本",
               "answer_model": (model or "codex 缺省") if who == "codex" else (cfg.get("claude_answer_model") or "claude -p 本机缺省")
               + (f"（{cfg['claude_answer_effort']}）" if who == "claude" and cfg.get("claude_answer_effort") else ""), "judge_model": "脚本", "usage": tokens.LOG,
               "ctx": fp.ctx(qs, injected, private=Path(a.private)), "skills": sorted(md), "n": a.n,
               "archive": f"{run_arc.name}（归档目录下）", "results": res, "fails": fails, "archive_errors": ARC_ERR}
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    name = f"{stamp}-触发组-{a.author}出题.json"
    (out / name).write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for qid, r in res.items():
        print(qid, f"{r['pass']}/{r['runs']}", f"未判 {r['unjudged']}" if r["unjudged"] else "", f"{r['secs']} 秒")
    print("汇总", out.name + "/" + name, "；原始", run_arc)
    print("SUMMARY", (out / name).resolve())


if __name__ == "__main__":
    main()
