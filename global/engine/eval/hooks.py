"""钩子组机制题运行器（确定性，不调用模型）。

题库：<题库目录>/*.json，每个文件是一组题（JSON 数组），只跑 type=机制 的题。
每题在 claude、codex 两种客户端各跑两次：
  正跑：带钩子，结果须等于 expect.block；
  反跑：不跑钩子（相当于删掉这条规则），expect.block 为真的题此时必须挂，否则题是空的。
原始输出写入归档目录（SAI_EVAL_ARCHIVE，或私有仓 personal/eval/配置.json 的 archive），本机不留；
汇总写入 --out 目录并入库，不过的题把原始输出一并写进汇总。
--check（提交检查用）：不写归档、不写汇总，只打印不过的题和原始输出，有不过即退出码 1（《分层规格》第三节例外）。
规格：docs/设计/搭建/通用层搭建.html「eval 落地策略」；docs/设计/仓库与文档/分层规格.html。
"""
import argparse, datetime, json, os, subprocess, sys, tempfile
from pathlib import Path

CLIENTS = ("claude", "codex")


def archive_dir(private: Path) -> Path:
    a = os.environ.get("SAI_EVAL_ARCHIVE")
    if not a:
        cfg = private / "personal/eval/配置.json"
        a = json.loads(cfg.read_text(encoding="utf-8"))["archive"]
    p = Path(a)
    probe = p / f".write-test-{os.getpid()}"  # 按进程区分：并发跑共用一个名字会在 SMB 上互相锁住
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok"); probe.unlink()
    except OSError as e:
        sys.exit(f"归档目录不可写（NAS 未挂载？）：{p}：{e}。按规格不跑。")
    return p


def transcript(client: str, user_text: str, path: Path, usage=None):
    if client == "claude":
        rows = [{"type": "user", "message": {"role": "user", "content": user_text}}]
        if usage is not None:  # 题给上下文用量（M1）：写一条带 usage 的回复
            rows.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "…"}],
                                                          "usage": {"input_tokens": usage}}})
    else:
        rows = [{"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "t1",
                 "item": {"type": "UserMessage", "content": [{"text": user_text}]}}}]
        if usage is not None:
            rows.append({"type": "event_msg", "payload": {"type": "token_count",
                         "info": {"last_token_usage": {"input_tokens": usage}}}})
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def unique_dir(parent: Path, name: str) -> Path:
    """新建不重名的目录：同一秒并发跑时按序号避让（缺口 25）。"""
    for i in range(100):
        d = parent / (name if i == 0 else f"{name}-{i}")
        try:
            d.mkdir(); return d
        except FileExistsError:
            continue
    raise RuntimeError(f"{parent} 下 {name} 重名过多")


def home_rel(p) -> str:
    """汇总里记路径：家目录下的写成 ~/…，不把本机家目录绝对路径写进公开仓结果（公私分流）。"""
    p = Path(p).resolve()
    try:
        return "~/" + str(p.relative_to(Path.home().resolve()))
    except ValueError:
        return str(p)


def unhooked_root(hooks_root: Path, hook: str, work: Path) -> Path:
    """反跑用：复制钩子目录，登记表里去掉被测钩子，真实走一遍 run.py（S20）。"""
    d = work / f"unhooked-{hook}"
    if not d.exists():
        import shutil
        shutil.copytree(hooks_root / "hooks", d / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
        reg = d / "hooks/user-hooks.json"
        cfg = json.loads(reg.read_text(encoding="utf-8"))
        cfg["hooks"] = [h for h in cfg["hooks"] if os.path.basename(h.get("script", "")) != hook + ".py"]
        reg.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    return d


PRIVATE = ""  # 私有仓路径（--private）：传给钩子，检测快照里也读得到台账等私有数据


def hook_env(q, work: Path, client: str = "", with_hook: bool = True):
    """钩子环境：去掉本机 T3 线程变量，只用题给的 input.env（M1 按它判断是否在 T3 里）；
    交接标记写进本次工作目录下按题、客户端、正反跑分开的子目录：M1「同一会话只拦一次」靠标记，共用目录时前一道题的标记会让后一道题放行。"""
    env = {k: v for k, v in os.environ.items() if k != "T3CODE_THREAD_ID"}
    mark = work / "handoff" / f"{q['id']}-{client or 'x'}-{'正' if with_hook else '反'}"
    env.update({"SAI_HOOK_STRICT": "1", "SAI_HANDOFF_DIR": str(mark), **({"SAI_PRIVATE": PRIVATE} if PRIVATE else {})})
    env.update(q["input"].get("env") or {})
    return env


def run_one(q, client, hooks_root: Path, with_hook: bool, work: Path):
    """with_hook=False 为反跑：被测钩子从登记表拆掉后跑真实入口。返回 error 非空表示钩子出错（不算拦也不算放）。"""
    if not with_hook:
        hooks_root = unhooked_root(hooks_root, q["input"]["hook"], work)
    payload = {"hook_event_name": "Stop", "cwd": str(work), "stop_hook_active": False,
               "last_assistant_message": q["input"]["assistant"]}
    if q["input"].get("user") is not None:
        t = work / f"{q['id']}-{client}.jsonl"
        transcript(client, q["input"]["user"], t, q["input"].get("usage"))
        payload["transcript_path"] = str(t)
    cmd = [sys.executable, "-I", str(hooks_root / "hooks/run.py"), "Stop", "--only", q["input"]["hook"]]
    if client == "codex":
        payload.update({"session_id": "eval", "turn_id": "t1"})
        cmd += ["--client", "codex"]
    r = subprocess.run(cmd, input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                       text=True, cwd=work, timeout=30, env=hook_env(q, work, client, with_hook))
    if r.returncode not in (0, 2):  # 严格模式：子钩子异常、超时、意外退出码（S19）
        return {"block": None, "error": f"退出码 {r.returncode}：{r.stderr.strip()[-300:]}", "stdout": r.stdout, "stderr": r.stderr, "code": r.returncode}
    block = r.returncode == 2
    try:
        block = block or json.loads(r.stdout or "{}").get("decision") == "block"
    except json.JSONDecodeError:
        pass
    return {"block": block, "stdout": r.stdout, "stderr": r.stderr, "code": r.returncode}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bank", required=True, help="题库目录")
    ap.add_argument("--out", help="汇总输出目录（入库）；--check 时不用")
    ap.add_argument("--check", action="store_true", help="提交检查：不归档、不写汇总")
    ap.add_argument("--private", default=os.environ.get("SAI_PRIVATE", str(Path(__file__).resolve().parents[3].parent / "SAI-private")))
    ap.add_argument("--hooks-root", default=str(Path(__file__).resolve().parents[1]), help="含 hooks/run.py 的目录，缺省为本仓 global/engine")
    ap.add_argument("--trigger", default="手动")
    a = ap.parse_args()
    global PRIVATE
    PRIVATE = str(Path(a.private).resolve())
    if not a.check and not a.out:
        ap.error("非 --check 时必须给 --out")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_arc = None
    if not a.check:
        run_arc = unique_dir(archive_dir(Path(a.private)), f"hooks-{stamp}")
    qs = [q for f in sorted(Path(a.bank).glob("*.json")) for q in json.loads(f.read_text(encoding="utf-8"))
          if q.get("type") == "机制" and q.get("status") != "退役"]
    results, fails = [], []
    with tempfile.TemporaryDirectory() as td:  # 非 git 目录，避免读到真实项目的声明文件
        work = Path(td)
        for q in qs:
            exp = bool(q["expect"]["block"])
            row = {"id": q["id"], "rule": q["rule"], "expect_block": exp}
            for c in CLIENTS:
                pos = run_one(q, c, Path(a.hooks_root), True, work)
                neg = run_one(q, c, Path(a.hooks_root), False, work)
                if run_arc: (run_arc / f"{q['id']}-{c}.json").write_text(json.dumps(pos, ensure_ascii=False, indent=1), encoding="utf-8")
                ok_pos = None if pos.get("error") else pos["block"] == exp
                ok_neg = (None if neg.get("error") else neg["block"] != exp) if exp else None  # 只对应拦的题有意义
                row[c] = {"正跑": {True: "过", False: "不过", None: "出错"}[ok_pos],
                          "反跑": ("出错" if exp and neg.get("error") else {True: "挂（题有效）", False: "没挂（题为空）", None: "不适用"}[ok_neg])}
                if ok_pos is not True or ok_neg is False or (exp and neg.get("error")):
                    fails.append({"id": q["id"], "client": c, "raw": pos})
            results.append(row)
    if a.check:
        for f in fails:
            print(f"机制题不过：{f['id']}（{f['client']}）", json.dumps(f["raw"], ensure_ascii=False)[:800])
        print(f"机制题 {len(qs)} 道，不过 {len(fails)} 处")
        sys.exit(1 if fails else 0)
    sys.path.insert(0, str(Path(__file__).resolve().parent)); import fp
    c = fp.ctx(qs, private=Path(a.private))
    c["hooks"] = {q["input"]["hook"]: fp.hook_fp(q["input"]["hook"], Path(a.hooks_root).parent.parent) for q in qs}
    summary = {"run": stamp, "kind": "钩子组机制题", "trigger": a.trigger, "hooks_root": home_rel(a.hooks_root), "ctx": c,
               "archive": f"{run_arc.name}（归档目录下）", "total": len(qs), "results": results, "fails": fails}
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    (out / f"{stamp}-钩子组.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in results:
        print(r["id"], r["rule"], "应拦" if r["expect_block"] else "应放", "| claude", r["claude"], "| codex", r["codex"])
    print(f"不过 {len(fails)} 处；汇总 {out.name}/{stamp}-钩子组.json；原始输出 {run_arc}")


if __name__ == "__main__":
    main()
