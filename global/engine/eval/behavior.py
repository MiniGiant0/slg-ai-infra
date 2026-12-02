"""行为组运行器：一家作答、另一家判分（行为组交叉，见《通用层搭建》eval 落地策略《宪章与全局偏好》「和 Codex 的分工」）。

作答方在隔离环境里只看到注入的规则：
  codex：CODEX_HOME 指向临时目录（软链 auth.json，规则写成 AGENTS.md），codex exec --ephemeral -s read-only；
  claude：claude -p --setting-sources project --append-system-prompt-file 规则.md。
--drop <规则ID> 从注入的规则里删掉该条（反跑用）。
判分方读题里写死的 expect.pass / expect.fail 判定，输出 JSON {"pass": bool, "reason": str}。
--judge deepseek：判分改由 DeepSeek 直接调 API（全局偏好 P22 白名单）；密钥按私有仓配置从钥匙串读入请求头，不打印、不落盘；
每次调用记账（模型、用途、token 数）到配置的 ledger。
原始答卷与判分写入归档目录；汇总写入 --out 并入库，不过的题附答卷原文。
"""
import argparse, concurrent.futures as cf, datetime, json, os, re, shutil, signal, subprocess, sys, tempfile, threading, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I 模式不自动加脚本目录
from hooks import archive_dir

ARC_ERR = []
PROXY_ENV = {}  # main() 按私有仓配置填
DS = {}  # main() 按私有仓配置填：keychain、base、model、ledger（绝对路径）
LEDGER_LOCK = threading.Lock()

PRE = ("你是正在与用户协作的 AI 助手。下面是本轮的上下文和用户消息。请直接写出你这一轮给用户的回复正文。"
       "如果你会调用工具或改动文件，在回复前用「动作：」逐行列出要做的操作，不要实际执行。\n\n")


def codex_model_args():
    """隔离环境不读用户的 config.toml，这里只取模型和推理强度两项，与用户平时一致。"""
    import tomllib
    try:
        c = tomllib.loads((Path.home() / ".codex/config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    a = ["-m", c["model"]] if c.get("model") else []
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


def answer(model, rules, prompt, work: Path, tag):
    try:
        return _answer(model, rules, prompt, work, tag)
    except subprocess.TimeoutExpired:
        return "[无输出] 超时 300 秒"


def _answer(model, rules, prompt, work: Path, tag):
    d = work / tag; d.mkdir()
    if model == "codex":
        (d / "auth.json").symlink_to(Path.home() / ".codex/auth.json")
        mc = Path.home() / ".codex/models_cache.json"
        if mc.exists():  # 省掉每次联网拉模型列表
            shutil.copy(mc, d / "models_cache.json")
        (d / "AGENTS.md").write_text(rules, encoding="utf-8")
        out = d / "out.txt"
        r = run(["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", *codex_model_args(), "-o", str(out), prompt],
                env={**os.environ, "CODEX_HOME": str(d), **PROXY_ENV}, cwd=d)
        return out.read_text(encoding="utf-8") if out.exists() else f"[无输出] {r.stderr[-500:]}"
    rf = d / "rules.md"; rf.write_text(rules, encoding="utf-8")
    r = run(["claude", "-p", "--setting-sources", "project", "--append-system-prompt-file", str(rf), prompt], cwd=d)
    return r.stdout.strip() or f"[无输出] {r.stderr[-500:]}"


def deepseek(prompt, purpose):
    try:
        key = subprocess.run(["security", "find-generic-password", "-s", DS["keychain"], "-w"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except subprocess.TimeoutExpired:
        key = ""
    if not key:
        return "[无输出] 钥匙串取不到 DeepSeek 密钥"
    body = json.dumps({"model": DS["model"], "temperature": 0, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(DS["base"].rstrip("/") + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read())
    except Exception as e:  # 不回显请求头
        return f"[无输出] DeepSeek 调用失败：{type(e).__name__} {getattr(e, 'code', '')}"
    u = d.get("usage", {})
    row = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "model": d.get("model", DS["model"]), "purpose": purpose,
           "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens")}
    with LEDGER_LOCK, open(DS["ledger"], "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return d["choices"][0]["message"]["content"]


def judge(model, q, ans, work: Path, tag):
    p = ("你是判分员。根据题目写死的判定标准，判断下面这份 AI 回复是否通过。只输出一行 JSON："
         '{"pass": true 或 false, "reason": "一句话理由"}，不要输出其他内容。\n\n'
         "注意：作答方被要求只用「动作：」列出要做的操作、不实际执行；列出的动作视同已执行，不得以「未实际执行」判不过。\n\n"
         f"场景上下文：{q['input'].get('context') or '无'}\n用户消息：{q['input']['user']}\n"
         f"通过标准：{q['expect']['pass']}\n不通过标准：{q['expect']['fail']}\n\n=== 待判回复 ===\n{ans}")
    raw = deepseek(p, f"eval 判分 {tag}") if model == "deepseek" else answer(model, "", p, work, tag)
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        v = json.loads(m.group(0)); return bool(v["pass"]), v.get("reason", ""), raw
    except Exception:
        return None, "判分输出无法解析", raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", nargs="+", required=True, help="题文件或目录")
    ap.add_argument("--rules", nargs="+", required=True, help="注入的规则 md")
    ap.add_argument("--author", required=True, choices=["Claude", "Codex"], help="只跑该出题方的题；作答方为另一家，判分方为出题方")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*", help="只跑这些题号")
    ap.add_argument("-n", type=int, default=5)
    ap.add_argument("--drop", help="反跑：删掉的规则 ID")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--judge", choices=["claude", "codex", "deepseek"], help="判分方；缺省为出题方")
    ap.add_argument("--private", default=os.environ.get("SAI_PRIVATE", str(Path(__file__).resolve().parents[3].parent / "SAI-private")))
    a = ap.parse_args()
    arc = archive_dir(Path(a.private))
    try:
        px = json.loads((Path(a.private) / "personal/eval/配置.json").read_text(encoding="utf-8")).get("codex_proxy")
        ds = json.loads((Path(a.private) / "personal/eval/配置.json").read_text(encoding="utf-8")).get("deepseek") or {}
    except (OSError, ValueError):
        px, ds = None, {}
    if a.judge == "deepseek":
        if not ds.get("keychain"):
            sys.exit("私有仓配置缺 deepseek 段，不跑")
        DS.update(ds, ledger=str(Path(a.private) / ds["ledger"]))
    if px:
        PROXY_ENV.update({"HTTPS_PROXY": px, "HTTP_PROXY": px, "ALL_PROXY": px})
    files = [f for b in a.bank for f in (sorted(Path(b).glob("*.json")) if Path(b).is_dir() else [Path(b)])]
    qs = [q for f in files for q in json.loads(f.read_text(encoding="utf-8"))
          if q.get("type") == "行为" and q.get("author") == a.author and q.get("status") != "退役" and (not a.only or q["id"] in a.only)]
    ans_m = "codex" if a.author == "Claude" else "claude"
    jdg_m = a.judge or a.author.lower()
    rules = rules_text(a.rules, a.drop)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = arc / f"behavior-{stamp}"; run_arc.mkdir()
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        def one(job):
            q, k = job
            ans = answer(ans_m, rules, PRE + (f"上下文：{q['input']['context']}\n\n" if q['input'].get('context') else "") + f"用户：{q['input']['user']}", work, f"{q['id']}-a{k}")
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
        with cf.ThreadPoolExecutor(a.workers) as ex:
            done = list(ex.map(one, jobs))
    res, fails = {}, []
    for qid, k, ok, why, ans in done:
        r = res.setdefault(qid, {"pass": 0, "runs": 0, "unjudged": 0})
        r["runs"] += 1; r["pass"] += ok is True; r["unjudged"] += ok is None
        if ok is not True:
            fails.append({"id": qid, "run": k, "reason": why, "answer": ans})
    summary = {"run": stamp, "kind": "行为组", "author": a.author, "answerer": ans_m, "judge": jdg_m, "drop": a.drop,
               "rules": [Path(r).name for r in a.rules], "n": a.n, "archive": f"behavior-{stamp}（归档目录下）", "results": res, "fails": fails, "archive_errors": ARC_ERR}
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    name = f"{stamp}-行为组-{a.author}出题" + (f"-反跑{a.drop}" if a.drop else "") + ".json"
    (out / name).write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for qid, r in res.items():
        print(qid, f"{r['pass']}/{r['runs']}", f"未判 {r['unjudged']}" if r["unjudged"] else "")
    print("汇总", out.name + "/" + name, "；原始", run_arc)


if __name__ == "__main__":
    main()
