"""closeday：前一天的验收与汇报（设计见 docs/设计/搭建/closeday搭建.html「三、设计」，操作集 O1～O12）。

用法：python3 -I global/engine/eval/closeday.py [--only 题号 ...] [-n 3] [--no-commit]
  --only       只跑这些题（正跑、反跑都按它筛；机制题照跑）
  -n           每题遍数，缺省 3
  --no-commit  测试用：不转生效、不提交，报告写到本轮目录而不是私有仓
两仓：SAI_HOME、SAI_PRIVATE；缺省为本脚本往上三级、其同级的 SAI-private。
本轮目录：~/.cache/sai/closeday/<时间戳>（快照、续跑状态 state.json、日志），不进仓、不放 NAS。
各步独立：某步失败记原因，接着做下一步；报告照出。
"""
import argparse, datetime, html, json, os, re, shutil, subprocess, sys, tempfile, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # -I 模式不自动加脚本目录
import rulecheck  # noqa: E402
import fp  # noqa: E402
import skillrun  # noqa: E402
from hooks import archive_dir  # noqa: E402

PUBLIC = Path(os.environ.get("SAI_HOME") or HERE.parents[2]).resolve()
PRIVATE = Path(os.environ.get("SAI_PRIVATE") or PUBLIC.parent / "SAI-private").resolve()
CACHE = Path(os.environ.get("SAI_CLOSEDAY_CACHE") or Path.home() / ".cache/sai/closeday")  # 可注入：真跑与克隆实测不碰本机正式轮次
REPOS = {"公开仓": (PUBLIC, "global/eval"), "私有仓": (PRIVATE, "personal/eval")}
AUTHORS = ("Claude", "Codex")
ID = re.compile(rf"\b({rulecheck.ID})\b")
COAUTHOR = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
DERIVED = ("judge", "promote", "verify", "coverage", "work")


def now():
    return datetime.datetime.now().replace(microsecond=0)


def need(n):
    """过线：3 遍过 2 遍；一般化为 ceil(2n/3)。"""
    return (2 * n + 2) // 3


def verdict(r, n):
    """过／不过／出错：未判的遍数不算不过；判了的不够过线、加上未判又可能过线时记「出错」。"""
    p, u = r.get("pass", 0), r.get("unjudged", 0)
    if p >= need(n):
        return "过"
    if p + u >= need(n) and u:
        return "出错"
    return "不过"


def rules_of(q):
    r = q.get("rule")
    if isinstance(r, list):
        return [x for x in r if x]
    found = ID.findall(r or "")
    return found or ([r] if r else [])


def git(repo, *a, check=False):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(a)}：{(r.stderr or r.stdout).strip()[-400:]}")
    return r


def load_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def dump(p, d):
    Path(p).write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


class Run:
    def __init__(self, a):
        self.a, self.t0 = a, time.time()
        self.cfg = load_json(PRIVATE / "personal/eval/配置.json", {}) or {}
        self.args_key = {"only": sorted(a.only or []), "n": a.n, "no_commit": a.no_commit}
        self.dir = self.find_or_create()
        self.snap = self.dir / "快照"
        self.log = (self.dir / "log.txt").open("a", encoding="utf-8")
        self.dirty = False  # 本次调用跑过模型或钩子：派生步骤要重算

    # ---------- O11 续跑 ----------
    def find_or_create(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        for d in sorted(CACHE.iterdir(), reverse=True):
            st = load_json(d / "state.json")
            if st and not st.get("finished") and st.get("args") == self.args_key:
                self.state = st
                self.state["resumed"] = self.state.get("resumed", 0) + 1
                return d
        t = now()
        d = CACHE / t.strftime("%Y%m%d-%H%M%S")
        d.mkdir()
        self.state = {"started": t.isoformat(), "args": self.args_key, "finished": False, "resumed": 0, "steps": {}}
        return d

    def save(self):
        dump(self.dir / "state.json", self.state)

    def lock(self):
        lk = self.dir / "lock"
        if lk.exists():
            try:
                os.kill(int(lk.read_text()), 0)
                sys.exit(f"本轮已有进程在跑（{lk}），不重复启动")
            except (ValueError, ProcessLookupError, PermissionError):
                pass
        lk.write_text(str(os.getpid()))

    def say(self, *m):
        line = f"[{now().strftime('%H:%M:%S')}] " + " ".join(str(x) for x in m)
        print(line, flush=True); self.log.write(line + "\n"); self.log.flush()

    def step(self, key, title, fn, *, blocked=None, cached=True):
        """跑一个子步骤：已完成的跳过；blocked 为原因时记「未跑」；异常记「出错」，不中断。"""
        st = self.state["steps"].get(key)
        if cached and st and st["status"] == "完成" and not (key in DERIVED and self.dirty):
            return st
        if blocked:
            st = {"title": title, "status": "未跑", "reason": blocked}
        else:
            self.say("开始", title)
            t = time.time()
            try:
                data, note = fn()
                st = {"title": title, "status": "完成", "reason": note or "", "data": data}
            except Exception as e:  # 单步失败不中断
                st = {"title": title, "status": "出错", "reason": f"{type(e).__name__}: {e}"[:600]}
                self.log.write(traceback.format_exc())
            st["secs"] = round(time.time() - t)
            self.say("结束", title, st["status"], st["reason"][:200])
        self.state["steps"][key] = st
        self.save()
        return st

    # ---------- O1 预检 ----------
    def preflight(self):
        pf = {}
        try:
            arc = archive_dir(PRIVATE)
            pf["nas"] = {"ok": True, "note": str(arc)}
        except SystemExit as e:
            pf["nas"] = {"ok": False, "note": str(e)}
        except Exception as e:
            pf["nas"] = {"ok": False, "note": f"读归档配置出错：{e}"}
        pf["claude"] = self.probe_claude()
        pf["codex"] = self.probe_codex()
        for name, (repo, _) in REPOS.items():
            r = git(repo, "status", "--porcelain")
            if r.returncode:
                pf[f"git:{name}"] = {"ok": False, "note": r.stderr.strip()[:300]}
            else:
                lines = [l for l in r.stdout.splitlines() if l.strip()]
                pf[f"git:{name}"] = {"ok": True, "dirty": [l[3:] for l in lines],
                                     "note": f"有 {len(lines)} 个未提交改动" if lines else "干净"}
        self.state["preflight"] = pf
        self.save()
        for k, v in pf.items():
            self.say("预检", k, "通" if v["ok"] else "不通", v["note"][:200])
        return pf

    def probe_claude(self):
        try:
            with tempfile.TemporaryDirectory() as td:
                r = subprocess.run(["claude", "-p", "--setting-sources", "project", "只回复 OK 两个字母"], cwd=td,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
            ok = r.returncode == 0 and r.stdout.strip() != ""
            return {"ok": ok, "note": "claude -p 正常" if ok else f"claude -p 失败（退出码 {r.returncode}）：{(r.stderr or r.stdout).strip()[-300:]}"}
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "note": f"claude -p 失败：{e}"}

    def probe_codex(self):
        import behavior
        model = self.answer_model()
        px = self.cfg.get("codex_proxy")
        if px:
            behavior.PROXY_ENV.update({"HTTPS_PROXY": px, "HTTP_PROXY": px, "ALL_PROXY": px})
        try:
            with tempfile.TemporaryDirectory() as td:
                out = behavior.answer("codex", "", "只回复 OK 两个字母", Path(td), "probe", model)
            ok = not out.startswith("[无输出]") and out.strip() != ""
            return {"ok": ok, "note": f"codex exec（{model}）正常" if ok else f"codex exec（{model}）失败：{out[-300:]}"}
        except Exception as e:
            return {"ok": False, "note": f"codex exec 失败：{e}"}

    def answer_model(self):
        import behavior
        return self.cfg.get("codex_model") or behavior.codex_config().get("model") or "codex 缺省"

    # ---------- O2 统计范围 ----------
    def scope(self):
        if "since" not in self.state:
            prev = self.prev_report()
            if prev:
                self.state["since"], self.state["since_src"] = prev["started"], f"上次完成的 closeday（{prev['date']}）"
            else:
                d = datetime.datetime.fromisoformat(self.state["started"]).date() - datetime.timedelta(days=1)
                self.state["since"], self.state["since_src"] = f"{d.isoformat()}T00:00:00", "无上次完成的 closeday，取前一个自然日 00:00"
            self.state["until"] = self.state["started"]
            self.save()

    def prev_report(self):
        best = None
        for f in (PRIVATE / "personal/closeday").glob("*.json"):
            d = load_json(f)
            if d and d.get("complete") and d.get("started") and d["started"] < self.state["started"]:
                if not best or d["started"] > best["started"]:
                    best = d
        return best

    # ---------- O3 快照 ----------
    def snapshot(self):
        if self.snap.exists():
            shutil.rmtree(self.snap)
        n_md, n_q, mds = 0, 0, []
        for name, (repo, _) in REPOS.items():  # 快照取导出 md：先核对与 HTML 一致（S22）
            c = subprocess.run([sys.executable, "-I", str(PUBLIC / "global/engine/docs/export_md.py"), "--check", "--repo", str(repo)],
                               capture_output=True, text=True)
            if c.returncode:
                raise RuntimeError(f"{name}导出 md 与 HTML 不一致，先运行 export_md.py --repo {repo} 再跑：{(c.stdout + c.stderr).strip()[-300:]}")
        for name, (repo, eval_rel) in REPOS.items():
            root = self.snap / name
            for f in (repo / eval_rel / "题").glob("*.json"):
                dst = root / f.relative_to(repo); dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst); n_q += 1
        pub, priv = self.snap / "公开仓", self.snap / "私有仓"
        shutil.copytree(PUBLIC / "global/skills", pub / "global/skills")  # 题的 input.skill 从快照取
        for s in (pub / "global/skills").glob("*/SKILL.md"):  # 技能声明的目录外依赖一并入快照（S33，与技能指纹同一份清单）
            for d in fp.skill_deps(s.parent.name, PUBLIC):
                if (PUBLIC / d).is_file():
                    (pub / d).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(PUBLIC / d, pub / d)
        shutil.copytree(PUBLIC / "global/engine/hooks", pub / "global/engine/hooks", ignore=shutil.ignore_patterns("__pycache__"))  # 机制题钩子从快照取
        for p in rulecheck.pages(PUBLIC, PRIVATE):
            t = p.read_text(encoding="utf-8")
            d, r = rulecheck.ids(t)
            if not (d or r):
                continue
            repo, root = (PUBLIC, pub) if p.is_relative_to(PUBLIC) else (PRIVATE, priv)
            dst = root / p.relative_to(repo); dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            if not d:
                continue
            m = re.search(r'<meta name="sai-export" content="([^"]+)"', t)
            rel = Path(m.group(1)) if m else Path(str(p.relative_to(repo)).replace("/设计/", "/规格/", 1)).with_suffix(".md")
            md = repo / rel
            if not md.is_file():
                raise RuntimeError(f"规则页 {p.name} 的导出 md 不存在：{rel}")
            dst = root / rel; dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(md, dst); mds.append(str(dst)); n_md += 1
        mds.sort(key=lambda x: (not x.startswith(str(priv)), x))  # 私有层在前，与此前手动跑的注入顺序一致
        rules = fp.Rules(pub, priv)
        qfp = {q["id"]: {"q": fp.qfp(q), "basis": fp.current(q, rules)}
               for name in REPOS for _, q in self.snap_questions(name) if q.get("status") != "退役"}
        return {"rules_md": mds, "qfp": qfp}, f"规则 md {n_md} 份、题文件 {n_q} 个"

    def snap_questions(self, name):
        root = self.snap / name / REPOS[name][1] / "题"
        out = []
        for f in sorted(root.glob("*.json")):
            for q in json.loads(f.read_text(encoding="utf-8")):
                out.append((f.relative_to(self.snap / name), q))
        return out

    def picked(self, q):
        return q.get("type") == "行为" and q.get("status") != "退役" and (not self.a.only or q["id"] in self.a.only)

    # ---------- O4 / O5 调 behavior.py ----------
    def behavior(self, name, author, ids=None, drop=None, script="behavior.py", skills=None):
        repo, eval_rel = REPOS[name]
        cmd = [sys.executable, "-I", str(HERE / script), "--bank", str(self.snap / name / eval_rel / "题"),
               "--rules", *self.state["steps"]["snapshot"]["data"]["rules_md"], "--author", author,
               "--out", str(self.out_dir(name)), "-n", str(self.a.n), "--private", str(PRIVATE),
               "--skills", str(skills or self.snap / "公开仓/global/skills")]
        if ids:
            cmd += ["--only", *ids]
        if drop:
            cmd += ["--drop", drop]
        self.dirty = True
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.log.write(r.stdout + r.stderr)
        m = re.search(r"^SUMMARY (.+)$", r.stdout, re.M)
        if r.returncode or not m:
            raise RuntimeError(f"{script} 退出码 {r.returncode}：{(r.stderr or r.stdout).strip()[-400:]}")
        s = load_json(m.group(1))
        return {"summary": m.group(1), "results": s["results"], "fails": s["fails"], "archive": s["archive"],
                "answer_model": s.get("answer_model"), "archive_errors": s.get("archive_errors")}, ""

    def out_dir(self, name):
        """结果 JSON 目录：正式轮次进仓（报告时入库）；--no-commit 测试写本轮目录，不在仓里留未跟踪文件。"""
        repo, eval_rel = REPOS[name]
        d = self.dir / "结果" / name if self.a.no_commit else repo / eval_rel / "结果"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---------- O4c / O5 调 skillrun.py（真跑题） ----------
    def skillrun(self, name, author, ids, drop=None):
        """真跑题正跑或删步反跑；夹具取两仓工作区（快照不含整仓），跑完由 promote／verify 按指纹核对是否还是现版（S31）。"""
        repo, eval_rel = REPOS[name]
        cmd = [sys.executable, "-I", str(HERE / "skillrun.py"), "--bank", str(self.snap / name / eval_rel / "题"),
               "--only", *ids, "--out", str(self.out_dir(name)), "-n", str(self.a.n)]
        if drop:
            cmd += ["--drop-step", drop[len("step:"):]]
        self.dirty = True
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           env={**os.environ, "SAI_HOME": str(PUBLIC), "SAI_PRIVATE": str(PRIVATE)})
        self.log.write(r.stdout + r.stderr)
        m = re.search(r"^SUMMARY (.+)$", r.stdout, re.M)
        if r.returncode or not m:
            raise RuntimeError(f"skillrun.py 退出码 {r.returncode}：{(r.stderr or r.stdout).strip()[-400:]}")
        s = load_json(m.group(1))
        if s.get("real_repo_touched"):  # S14：严重，成绩不用
            raise RuntimeError("真跑可能碰了真实仓，成绩作废：" + "；".join(s["real_repo_touched"])[:400])
        return {"summary": m.group(1), "results": s["results"], "fails": s["fails"], "archive": s["archive"],
                "answer_model": s.get("answer_model"), "archive_errors": s.get("archive_errors")}, ""

    def drop_skills(self, target):
        """行为题删步反跑：快照技能目录复制一份、删掉该步，作 behavior.py 的 --skills（不改 behavior.py）。"""
        _, sk, num = target.split(":", 2)
        d = self.dir / "删步" / f"{sk}-{num}"
        if d.exists():
            shutil.rmtree(d)
        shutil.copytree(self.snap / "公开仓/global/skills", d)
        f = d / sk / "SKILL.md"
        f.write_text(skillrun.drop_step(f.read_text(encoding="utf-8"), num)[0], encoding="utf-8")
        return d

    def reverse_targets(self, name, pick=None):
        """草稿题，加统计范围内内容有改动的题（与起点时刻该仓版本比，题 JSON 不同或新增）。
        pick 缺省为行为题；触发题（⑫）也按这个口径选：只跑草稿与改过的，生效且未变的不重跑。"""
        pick = pick or self.picked
        repo = REPOS[name][0]
        r = git(repo, "rev-list", "-1", f"--before={self.state['since']}", "HEAD")
        base = r.stdout.strip()
        old = {}
        if base:
            for rel in {str(f) for f, _ in self.snap_questions(name)}:
                o = git(repo, "show", f"{base}:{rel}")
                if o.returncode == 0:
                    for q in json.loads(o.stdout):
                        old[q.get("id")] = json.dumps(q, sort_keys=True, ensure_ascii=False)
        out = {}
        for f, q in self.snap_questions(name):
            if not pick(q):
                continue
            changed = old.get(q["id"]) != json.dumps(q, sort_keys=True, ensure_ascii=False)
            if q.get("status") == "草稿" or changed:
                out[q["id"]] = {"why": "草稿" if q.get("status") == "草稿" else "", "changed": changed}
                if changed:
                    out[q["id"]]["why"] = (out[q["id"]]["why"] + "、" if out[q["id"]]["why"] else "") + ("新增" if q["id"] not in old else "改过")
        return out

    # ---------- O6 hooks.py ----------
    def hooks(self, name):
        repo, eval_rel = REPOS[name]
        out = self.out_dir(name)
        cmd = [sys.executable, "-I", str(HERE / "hooks.py"), "--bank", str(self.snap / name / eval_rel / "题"),
               "--out", str(out), "--private", str(PRIVATE), "--trigger", "closeday", "--hooks-root", str(self.snap / "公开仓/global/engine")]
        self.dirty = True
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.log.write(r.stdout + r.stderr)
        m = re.search(r"汇总 \S+?/(\S+?-钩子组\.json)", r.stdout)
        if r.returncode or not m:
            raise RuntimeError(f"hooks.py 退出码 {r.returncode}：{(r.stderr or r.stdout).strip()[-400:]}")
        s = load_json(out / m.group(1))
        return {"summary": str(out / m.group(1)), "results": s["results"], "fails": len(s["fails"]), "archive": s["archive"]}, \
            f"{s['total']} 道，不过 {len(s['fails'])} 处"

    # ---------- O7 判定 ----------
    def judge(self):
        steps, n = self.state["steps"], self.a.n
        prev = self.prev_report() or {}
        prev_v = prev.get("verdicts", {})
        arc_root = self.cfg.get("archive", "")
        verdicts, todo = {}, []
        qinfo = {q["id"]: (name, q) for name in REPOS for _, q in self.snap_questions(name)}
        qfp = steps["snapshot"]["data"].get("qfp", {})
        refs = self.refs_by_rule()
        for key, st in steps.items():
            if not key.startswith("pos:") or st["status"] != "完成":
                continue
            d = st["data"]
            for qid, r in d["results"].items():
                v = verdict(r, n)
                name, q = qinfo[qid]
                cur = (qfp.get(qid) or {}).get("q")
                pv = prev_v.get(qid, {})
                same = cur is not None and pv.get("qfp") == cur  # 题改过（或上次没记指纹）：旧结论作废，不比较（S14）
                verdicts[qid] = {"repo": name, "rule": rules_of(q), "targets": fp.reverse_of(q), "type": q.get("type"),
                                 "status": q.get("status"), "verdict": v, "qfp": cur,
                                 "rate": f"{r['pass']}/{r['runs']}", "unjudged": r["unjudged"], "prev": pv.get("verdict") if same else None}
                cat = None
                if v == "不过" and verdicts[qid]["prev"] == "过":
                    cat = "由过变不过"
                elif v == "不过":
                    cat = "不过"
                elif v == "出错":
                    cat = "出错"
                if cat:
                    todo.append(self.todo_row(cat, qid, q, verdicts[qid]["rate"], d, arc_root))
        rev = {}
        for key, st in steps.items():
            if not key.startswith("neg:") or st["status"] != "完成":
                continue
            drop = key.split(":", 3)[3].removesuffix(":真跑")
            for qid, r in st["data"]["results"].items():
                v = verdict(r, n)
                rv = {"过": "未挂", "不过": "挂", "出错": "出错"}[v]
                rev.setdefault(qid, {})[drop] = {"result": rv, "rate": f"{r['pass']}/{r['runs']}"}
                if rv != "挂":
                    _, q = qinfo[qid]
                    cat, causes = ("出错", []) if rv == "出错" else ("反跑未挂", [])
                    if rv == "未挂" and drop.startswith("step:"):  # 删步没挂（S12）：剩余技能文本里仍有被删步的词，报归因不明
                        _, sk, num = drop.split(":", 2)
                        try:
                            md = (self.snap / "公开仓/global/skills" / sk / "SKILL.md").read_text(encoding="utf-8")
                            hits = skillrun.step_echoes(md, num)
                        except (OSError, ValueError) as ex:
                            hits, causes = [], [f"取不到被删步：{ex}"]
                        if hits:
                            causes.append("删后 SKILL.md 仍有被删步的词：" + "；".join(f"「{w}」第 {n} 行" for w, n, _ in hits[:6]))
                        elif not causes:
                            rev[qid][drop]["why"] = "未检出重复要求，该步或题疑似无效"
                    elif rv == "未挂":  # 删掉的规则无法从注入内容里隔离干净时，不判题无效，报归因不明（S21）
                        for s in fp.skills_of(q):
                            causes.append(f"注入的技能 {s} 仍在")
                        if refs.get(drop):
                            causes.append(f"规则 {'、'.join(refs[drop])} 引用 {drop}，删 {drop} 时仍在")
                        if causes:
                            cat = "归因不明"
                            rev[qid][drop]["why"] = "；".join(causes)
                    row = self.todo_row(cat, qid, q, f"{r['pass']}/{r['runs']}（删 {drop}）", st["data"], arc_root)
                    if causes:
                        row["source"] = "；".join(causes) + "。" + row["source"]
                    elif rev[qid][drop].get("why"):
                        row["source"] = rev[qid][drop]["why"] + "。" + row["source"]
                    todo.append(row)
        for key, st in steps.items():  # 机制题不过进待办（S23）
            if not key.startswith("hooks:") or st["status"] != "完成":
                continue
            for row in st["data"].get("results", []):
                bad = [f"{c} 正跑{x['正跑']}、反跑{x['反跑']}" for c in ("claude", "codex") if (x := row.get(c))
                       and (x["正跑"] != "过" or x["反跑"] in ("没挂（题为空）", "出错"))]
                if bad:
                    todo.append({"cat": "机制题不过", "id": row["id"], "rule": rules_of(row), "rate": "；".join(bad),
                                 "source": "", "archive": st["data"].get("archive", ""), "answers": []})
        order = {"由过变不过": 0, "不过": 1, "机制题不过": 2, "反跑未挂": 3, "归因不明": 4, "出错": 5}
        todo.sort(key=lambda x: (order[x["cat"]], x["id"]))
        return {"verdicts": verdicts, "reverse": rev, "todo": todo, "prev_date": prev.get("date")}, \
            f"正跑 {len(verdicts)} 题，要处理 {len(todo)} 条" + ("" if prev else "；无上次结果")

    def refs_by_rule(self):
        """规则 ID → 正文引用它的其他规则（快照里取）。"""
        rules, out = fp.Rules(self.snap / "公开仓", self.snap / "私有仓"), {}
        for rid, bodies in rules.body.items():
            for x in set(fp.ID.findall(" ".join(bodies))) - {rid}:
                out.setdefault(x, []).append(rid)
        return {k: sorted(v, key=rulecheck.rid_key) for k, v in out.items()}

    @staticmethod
    def todo_row(cat, qid, q, rate, d, arc_root):
        arc = d["archive"].split("（")[0]
        answers = [f for f in d["fails"] if f["id"] == qid]
        return {"cat": cat, "id": qid, "rule": rules_of(q), "rate": rate, "source": q.get("source", ""),
                "archive": str(Path(arc_root) / arc) if arc_root else arc,
                "answers": [{"run": f["run"], "reason": f["reason"], "answer": f["answer"]} for f in answers]}

    # ---------- O8 转生效 ----------
    def promote(self):
        j = self.state["steps"].get("judge", {}).get("data")
        if not j:
            raise RuntimeError("判定未完成")
        pf = self.state.get("preflight", {})
        rows, by_repo = [], {}
        steps = self.state["steps"]
        arc_err = {e.split(":")[0].rsplit("-", 1)[0] for k, s in steps.items() if k.startswith(("pos:", "neg:"))
                   for e in ((s.get("data") or {}).get("archive_errors") or [])}
        snap_fp = steps["snapshot"]["data"].get("qfp", {})
        live = {q["id"]: q for name, (repo, eval_rel) in REPOS.items() for f in sorted((repo / eval_rel / "题").glob("*.json"))
                for q in json.loads(f.read_text(encoding="utf-8"))}
        live_rules = fp.Rules(PUBLIC, PRIVATE)
        for qid, v in sorted(j["verdicts"].items()):
            if v["status"] != "草稿" or v["verdict"] != "过":
                continue
            if qid in arc_err:
                rows.append({"id": qid, "repo": v["repo"], "result": "保持草稿", "why": "答卷归档写入失败，成绩不用于转生效"}); continue
            lq, sf = live.get(qid), snap_fp.get(qid)
            if not lq or not sf or fp.qfp(lq) != sf["q"] or fp.current(lq, live_rules) != sf["basis"]:
                rows.append({"id": qid, "repo": v["repo"], "result": "保持草稿", "why": "跑完后题、规则、技能或钩子变了，成绩不对应现版"}); continue
            rv = j["reverse"].get(qid, {})
            missing = [r for r in v.get("targets", v["rule"]) if r not in rv]
            if missing or any(x["result"] != "挂" for x in rv.values()):
                why = f"反跑缺 {'、'.join(missing)}" if missing else "反跑未全挂：" + "，".join(f"删 {k} {x['result']}" for k, x in rv.items() if x["result"] != "挂")
                rows.append({"id": qid, "repo": v["repo"], "result": "保持草稿", "why": why})
                continue
            if self.a.no_commit:
                rows.append({"id": qid, "repo": v["repo"], "result": "候选", "why": "--no-commit，未改题文件"})
                continue
            by_repo.setdefault(v["repo"], []).append((qid, v, f"closeday 正跑 {v['rate']} 过；反跑" + "、".join(f"删 {k} 后 {x['rate']} 挂" for k, x in rv.items())))
        qrepo = {q["id"]: (name, q) for name in REPOS for _, q in self.snap_questions(name)}
        for key, st in steps.items():  # 机制题草稿：两端正跑都过、应拦题反跑都挂 → 转生效（S27）
            if not key.startswith("hooks:") or st["status"] != "完成":
                continue
            for row in st["data"].get("results", []):
                name, q = qrepo.get(row["id"], (None, None))
                if not q or q.get("status") != "草稿":
                    continue
                xs = [row.get(c) or {} for c in ("claude", "codex")]
                ok = all(x.get("正跑") == "过" and x.get("反跑") in ("挂（题有效）", "不适用") for x in xs)
                lq, sf = live.get(row["id"]), snap_fp.get(row["id"])
                if not ok:
                    rows.append({"id": row["id"], "repo": name, "result": "保持草稿", "why": "机制题：" + "；".join(f"{c} 正跑{x.get('正跑')}、反跑{x.get('反跑')}" for c, x in zip(("claude", "codex"), xs))})
                elif not lq or not sf or fp.qfp(lq) != sf["q"] or fp.current(lq, live_rules) != sf["basis"]:
                    rows.append({"id": row["id"], "repo": name, "result": "保持草稿", "why": "跑完后题、规则、技能或钩子变了，成绩不对应现版"})
                elif self.a.no_commit:
                    rows.append({"id": row["id"], "repo": name, "result": "候选", "why": "--no-commit，未改题文件"})
                else:
                    by_repo.setdefault(name, []).append((row["id"], None, "closeday 机制题 claude、codex 正跑都过" + ("、反跑都挂" if row.get("expect_block") else "（应放题不做反跑）")))
        for name, items in by_repo.items():
            repo, eval_rel = REPOS[name]
            done, files = [], set()
            where = {q["id"]: str(rel) for rel, q in self.snap_questions(name)}
            dirty = {where[qid] for qid, _, _ in items if git(repo, "status", "--porcelain", "--", where[qid]).stdout.strip()}
            for qid, v, rv in items:  # 先查未提交改动，再改文件：同一文件里的多道题不互相挡
                rel = where[qid]; f = repo / rel
                if rel in dirty:
                    rows.append({"id": qid, "repo": name, "result": "跳过", "why": f"{rel} 有未提交改动"}); continue
                qs = json.loads(f.read_text(encoding="utf-8"))
                q = next((x for x in qs if x.get("id") == qid), None)
                if not q or q.get("status") != "草稿":
                    rows.append({"id": qid, "repo": name, "result": "跳过", "why": "真实题文件里已不是草稿"}); continue
                q["status"] = "生效"
                q.setdefault("history", []).append({
                    "date": datetime.date.fromisoformat(self.state["started"][:10]).isoformat(), "change": "草稿转生效", "why": rv})
                dump(f, qs)
                files.add(rel); done.append(qid)
            if not done:
                continue
            msg = f"closeday：转生效 {'、'.join(done)}\n\n{COAUTHOR}\n"
            r = git(repo, "commit", "-m", msg, "--", *sorted(files))
            if r.returncode:
                git(repo, "restore", "--staged", "--worktree", "--", *sorted(files))
                for qid in done:
                    rows.append({"id": qid, "repo": name, "result": "跳过", "why": f"提交被拦，已还原：{(r.stderr or r.stdout).strip()[-300:]}"})
            else:
                h = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
                for qid in done:
                    rows.append({"id": qid, "repo": name, "result": "已转生效", "why": f"提交 {h}"})
        n_ok = sum(r["result"] == "已转生效" for r in rows)
        return {"rows": rows}, f"转生效 {n_ok} 道" + ("（--no-commit）" if self.a.no_commit else "")

    # ---------- O8b 修改规则表 待验证 → 已验证（宪章 F3） ----------
    def verify(self):
        """修改规则表「待验证」行：行内规则 ID、技能挂的非退役题，本轮行为题全过线、反跑目标全挂、机制题两端都过，
        且跑完后题与依据指纹未变，才把该行改「已验证」；页面有未提交改动就跳过。--only、--no-commit 只列候选。"""
        j = self.state["steps"].get("judge", {}).get("data")
        if not j:
            raise RuntimeError("判定未完成")
        steps = self.state["steps"]
        snap_fp = steps["snapshot"]["data"].get("qfp", {})
        live = {q["id"]: (name, q) for name, (repo, eval_rel) in REPOS.items() for f in sorted((repo / eval_rel / "题").glob("*.json"))
                for q in json.loads(f.read_text(encoding="utf-8"))}
        live_rules = fp.Rules(PUBLIC, PRIVATE)
        arc_err = {e.split(":")[0].rsplit("-", 1)[0] for k, s in steps.items() if k.startswith(("pos:", "neg:"))
                   for e in ((s.get("data") or {}).get("archive_errors") or [])}
        tg = {qid for k in ("reverse_targets", "real_targets") for v in self.state.get(k, {}).values() for qid in v}
        hk = {row["id"]: row for k, s in steps.items() if k.startswith("hooks:") and s["status"] == "完成"
              for row in (s.get("data") or {}).get("results", [])}

        def why_not(qid, name, q, ids):
            lq, sf = q, snap_fp.get(qid)
            if not sf or fp.qfp(lq) != sf["q"] or fp.current(lq, live_rules) != sf["basis"]:
                return "本轮没跑到现版"
            if q.get("type") == "机制":
                row = hk.get(qid)
                xs = [(row or {}).get(c) or {} for c in ("claude", "codex")]
                ok = row and all(x.get("正跑") == "过" and x.get("反跑") in ("挂（题有效）", "不适用") for x in xs)
                return None if ok else "机制题未全过"
            v = j["verdicts"].get(qid)
            if not v or v["verdict"] != "过":
                return f"正跑{v['verdict'] if v else '未跑'}"
            if qid in arc_err:
                return "答卷归档写入失败"
            if qid in tg:
                rv = j["reverse"].get(qid, {})
                bad = [r for r in fp.reverse_of(q) if (rv.get(r) or {}).get("result") != "挂"]
                if bad:
                    return "反跑未全挂：删 " + "、".join(bad)
            return None

        rows, by_file = [], {}
        cell = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S)
        for name, root in (("公开仓", PUBLIC / "docs/设计"), ("私有仓", PRIVATE / "personal/docs/设计")):
            repo = REPOS[name][0]
            for p in sorted(root.rglob("*.html")):
                if "交接" in p.parts:
                    continue
                m = re.search(r'<section id="rulechanges">.*?<tbody>(.*?)</tbody>', p.read_text(encoding="utf-8"), re.S)
                if not m:
                    continue
                rel = str(p.relative_to(repo))
                for tr in re.findall(r"<tr[^>]*>.*?</tr>", m.group(1), re.S):
                    cs = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cell.findall(tr)]
                    if len(cs) < 4 or cs[-1] != "待验证":
                        continue
                    ids = set(ID.findall(cs[0]))
                    skills = set(re.findall(r"技能\s*([A-Za-z][\w-]*)", cs[0]))
                    base = {"repo": name, "page": rel, "rule": cs[0], "what": cs[1][:60]}
                    if not ids and not skills:
                        rows.append({**base, "result": "保持待验证", "why": "行内没有规则 ID 或技能名"}); continue
                    qs = [(qid, n, q) for qid, (n, q) in live.items() if q.get("status") != "退役"
                          and (ids & set(rules_of(q)) or skills & set(fp.skills_of(q)))]
                    if not qs:
                        rows.append({**base, "result": "保持待验证", "why": "没挂题（由 rule-change 当场定）"}); continue
                    bad = [f"{qid} {w}" for qid, n, q in sorted(qs) if (w := why_not(qid, n, q, ids))]
                    if bad:
                        rows.append({**base, "result": "保持待验证", "why": "；".join(bad)}); continue
                    ok = "、".join(qid for qid, _, _ in sorted(qs))
                    if self.a.only or self.a.no_commit:
                        rows.append({**base, "result": "候选", "why": f"{ok} 全过；部分跑或 --no-commit，不改页面"}); continue
                    by_file.setdefault((name, rel), []).append((tr, base, ok))
        for (name, rel), items in by_file.items():
            repo = REPOS[name][0]
            md = git(repo, "-c", "core.quotePath=false", "status", "--porcelain", "--", rel).stdout.strip()
            if md:
                rows += [{**b, "result": "跳过", "why": f"{rel} 有未提交改动"} for _, b, _ in items]; continue
            st0 = lambda: set(git(repo, "-c", "core.quotePath=false", "status", "--porcelain", "--untracked-files=no").stdout.splitlines())
            before = st0()
            f = repo / rel; t = f.read_text(encoding="utf-8")
            for tr, b, ok in items:
                new = re.sub(r"(<td[^>]*>)待验证(</td>\s*</tr>)$", r"\1已验证\2", tr)
                t = t.replace(tr, new, 1)
            f.write_text(t, encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(PUBLIC / "global/engine/docs/export_md.py"), "--repo", str(repo)],
                               capture_output=True, text=True)
            changed = sorted({l[3:] for l in st0() - before} | {rel})  # 只提交本步改的页和它的导出 md
            c = r if r.returncode else git(repo, "commit", "-m", f"closeday：修改规则表 {len(items)} 行转已验证（{rel}）\n\n{COAUTHOR}\n", "--", *changed)
            if c.returncode:
                git(repo, "restore", "--staged", "--worktree", "--", *changed)
                rows += [{**b, "result": "跳过", "why": f"导出或提交失败，已还原：{(c.stderr or c.stdout).strip()[-300:]}"} for _, b, _ in items]
            else:
                h = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
                rows += [{**b, "result": "已验证", "why": f"{ok} 全过；提交 {h}"} for _, b, ok in items]
        n_ok = sum(r["result"] == "已验证" for r in rows)
        return {"rows": rows}, f"转已验证 {n_ok} 行，保持待验证 {sum(r['result'] == '保持待验证' for r in rows)} 行"

    # ---------- O9 覆盖表 ----------
    def coverage(self):
        pub, priv = self.snap / "公开仓", self.snap / "私有仓"
        defined, retired, _ = rulecheck.load_rules(pub, priv)
        qs = rulecheck.load_questions(pub, priv)
        hung = rulecheck.rule_map(qs)
        j = (self.state["steps"].get("judge") or {}).get("data") or {"verdicts": {}}
        prev = (self.prev_report() or {}).get("rate_by_rule", {})
        rate = {}
        for qid, v in j["verdicts"].items():
            p, t = map(int, v["rate"].split("/"))
            for r in v["rule"]:
                a = rate.setdefault(r, [0, 0]); a[0] += p; a[1] += t
        rate_s = {k: f"{p}/{t}" for k, (p, t) in rate.items()}

        def change(r):
            if r not in rate_s:
                return "—"
            if r not in prev:
                return "无上次"
            a, b = (lambda s: int(s.split("/")[0]) / max(1, int(s.split("/")[1])))(rate_s[r]), \
                   (lambda s: int(s.split("/")[0]) / max(1, int(s.split("/")[1])))(prev[r])
            return f"{prev[r]} → {rate_s[r]}" + ("（降）" if a < b else "（升）" if a > b else "")
        rows = [{"rule": r, "kind": "未覆盖", "count": 0, "rate": "—", "change": "—"} for r in rulecheck.uncovered(defined, hung)]
        rows += [{"rule": str(q.get("rule")), "kind": "悬空", "count": 0, "rate": "—", "change": f"题 {q.get('id')} 挂在不存在的规则上"}
                 for _, q in rulecheck.dangling(qs, defined, retired)]
        live = {q.get("id"): q for _, q in qs if q.get("status") != "退役"}
        bad_by_rule = {}
        for qid, v in j["verdicts"].items():
            if v["verdict"] != "过":
                for r in v["rule"]:
                    bad_by_rule.setdefault(r, []).append(qid)
        only_draft = lambda r: all(live.get(i, {}).get("status") == "草稿" for i in hung[r])
        rows += [{"rule": r, "kind": "只有草稿" if only_draft(r) else "", "count": len(hung[r]), "rate": rate_s.get(r, "—"),
                  "change": change(r), "bad": "、".join(sorted(bad_by_rule.get(r, [])))}
                 for r in sorted((x for x in defined if x in hung), key=rulecheck.rid_key)]
        today = datetime.date.fromisoformat(self.state["started"][:10])
        hooks_v = {row["id"]: ("过" if all((row.get(c) or {}).get("正跑") == "过" for c in ("claude", "codex")) else "不过")
                   for k, s in self.state["steps"].items() if k.startswith("hooks:") and s["status"] == "完成" for row in s["data"].get("results", [])}
        per_q = []
        for qid, q in sorted(live.items(), key=lambda x: (x[1].get("rule") or "", x[0])):
            touched = [h.get("date") for h in q.get("history", []) if h.get("change") != "复核未改" and h.get("date")]
            days = (today - datetime.date.fromisoformat(max(touched))).days if q.get("status") == "草稿" and touched else None
            v = j["verdicts"].get(qid) or {}
            per_q.append({"id": qid, "rule": q.get("rule"), "type": q.get("type"), "status": q.get("status"), "draft_days": days,
                          "verdict": v.get("verdict") or hooks_v.get(qid) or "未跑", "rate": v.get("rate", "—")})
        n_od = sum(r["kind"] == "只有草稿" for r in rows)
        return {"rows": rows, "rate_by_rule": rate_s, "questions": per_q}, \
            f"规则 {len(defined)} 条，未覆盖 {sum(r['kind'] == '未覆盖' for r in rows)}，只有草稿 {n_od}，悬空 {sum(r['kind'] == '悬空' for r in rows)}"

    # ---------- O10 工作汇报 ----------
    def work(self):
        commits, pending = {}, []
        for name, (repo, _) in REPOS.items():
            r = git(repo, "log", f"--since={self.state['since']}", f"--until={self.state['until']}",
                    "--date=format:%m-%d %H:%M", "--format=%h%x09%ad%x09%s", check=True)
            commits[name] = [dict(zip(("hash", "date", "subject"), l.split("\t", 2))) for l in r.stdout.splitlines() if l]
        cell = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S)
        for name, root in (("公开仓", PUBLIC / "docs/设计"), ("私有仓", PRIVATE / "personal/docs/设计")):
            for p in sorted(root.rglob("*.html")):
                if "交接" in p.parts:
                    continue
                m = re.search(r'<section id="rulechanges">.*?<tbody>(.*?)</tbody>', p.read_text(encoding="utf-8"), re.S)
                if not m:
                    continue
                rows = []
                for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
                    cs = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cell.findall(tr)]
                    if len(cs) < 4 or cs[0] == "—" or cs[-1] == "已验证":
                        continue
                    rows.append({"rule": cs[0], "what": cs[1], "source": cs[2], "status": cs[-1]})
                if rows:
                    pending.append({"repo": name, "page": str(p.relative_to(PUBLIC if name == "公开仓" else PRIVATE)), "rows": rows})
        return {"commits": commits, "pending": pending}, \
            f"提交 {sum(len(v) for v in commits.values())} 个，未到「已验证」{sum(len(x['rows']) for x in pending)} 行"

    # ---------- 主流程 ----------
    def go(self):
        self.lock()
        self.say("本轮目录", self.dir, "（续跑）" if self.state["resumed"] else "")
        pf = self.preflight()
        self.scope()
        self.step("snapshot", "快照", self.snapshot)
        snap_ok = self.state["steps"]["snapshot"]["status"] == "完成"
        nas = None if pf["nas"]["ok"] else "预检：NAS 归档不可写"
        model = None
        for who in ("claude", "codex"):
            if not pf[who]["ok"]:
                model = f"预检：{who} 不通（两组行为题一组作答、一组判分都要用它）"
                break
        no_snap = None if snap_ok else "快照未完成"
        # O4 正跑
        for name in REPOS:
            for au in AUTHORS:
                ids = [q["id"] for _, q in self.snap_questions(name) if self.picked(q) and q.get("author") == au] if snap_ok else [None]
                key, title = f"pos:{name}:{au}", f"正跑 {name} {au} 出题"
                if not ids:
                    self.state["steps"][key] = {"title": title, "status": "完成", "reason": "无题", "data": {"results": {}, "fails": [], "archive": ""}}
                    continue
                self.step(key, title, lambda n=name, a=au: self.behavior(n, a, self.a.only),
                          blocked=no_snap or nas or model)
        # O4b 触发题（⑫ 技能 eval）：草稿与改过的，作答方为出题方的另一家，脚本判
        trig = lambda q: q.get("type") == "触发" and q.get("status") != "退役" and (not self.a.only or q["id"] in self.a.only)
        for name in REPOS:
            if not snap_ok:
                break
            tg = self.reverse_targets(name, trig)
            for au in AUTHORS:
                ids = sorted(i for i, q in ((q["id"], q) for _, q in self.snap_questions(name)) if i in tg and q.get("author") == au)
                if ids:
                    self.step(f"pos:{name}:{au}:触发", f"触发题 {name} {au} 出题（{'、'.join(ids)}）",
                              lambda n=name, a=au, i=ids: self.behavior(n, a, i, script="skilltrigger.py"), blocked=nas or model)
        # O4c 真跑题（⑫）：草稿与改过的，作答方为出题方的另一家；脚本项先判，文本项交出题方
        real = lambda q: q.get("type") == "真跑" and q.get("status") != "退役" and (not self.a.only or q["id"] in self.a.only)
        for name in REPOS:
            if not snap_ok:
                break
            tg = self.reverse_targets(name, real)
            self.state.setdefault("real_targets", {})[name] = tg
            for au in AUTHORS:
                ids = sorted(i for i, q in ((q["id"], q) for _, q in self.snap_questions(name)) if i in tg and q.get("author") == au)
                if ids:
                    self.step(f"pos:{name}:{au}:真跑", f"真跑题 {name} {au} 出题（{'、'.join(ids)}）",
                              lambda n=name, a=au, i=ids: self.skillrun(n, a, i), blocked=nas or model)
        # O5 反跑：按题的反跑目标分组（fp.reverse_of：rule 删规则，step 删技能步骤）
        for name in REPOS:
            if not snap_ok:
                break
            tg = self.reverse_targets(name)
            self.state.setdefault("reverse_targets", {})[name] = tg
            rt = self.state["real_targets"].get(name, {})
            groups = {}
            for _, q in self.snap_questions(name):
                if q["id"] in tg or q["id"] in rt:
                    for r in fp.reverse_of(q):
                        groups.setdefault((q["author"], r, q["type"] == "真跑"), []).append(q["id"])
            for (au, drop, is_real), ids in sorted(groups.items()):
                key = f"neg:{name}:{au}:{drop}" + (":真跑" if is_real else "")
                title = f"反跑 {name} {au} 出题 删 {drop}（{'、'.join(ids)}）"
                if is_real and not drop.startswith("step:"):
                    self.state["steps"][key] = {"title": title, "status": "出错", "reason": "真跑题只支持删步反跑（step:）"}
                    continue
                if is_real:
                    fn = lambda n=name, a=au, i=ids, d=drop: self.skillrun(n, a, i, d)
                elif drop.startswith("step:"):
                    fn = lambda n=name, a=au, i=ids, d=drop: self.behavior(n, a, i, skills=self.drop_skills(d))
                else:
                    fn = lambda n=name, a=au, i=ids, d=drop: self.behavior(n, a, i, d)
                self.step(key, title, fn, blocked=nas or model)
        # O6 机制题
        for name in REPOS:
            has = snap_ok and any(q.get("type") == "机制" and q.get("status") != "退役" for _, q in self.snap_questions(name))
            if snap_ok and not has:
                self.state["steps"][f"hooks:{name}"] = {"title": f"机制题 {name}", "status": "完成", "reason": "无机制题", "data": {"results": []}}
                continue
            self.step(f"hooks:{name}", f"机制题 {name}", lambda n=name: self.hooks(n), blocked=no_snap or nas)
        self.save()
        # O7～O10
        self.step("judge", "判定", self.judge, blocked=no_snap)
        jd = self.state["steps"]["judge"]["status"] == "完成"
        self.step("promote", "草稿转生效", self.promote, blocked=None if jd else "判定未完成")
        self.step("verify", "待验证转已验证", self.verify, blocked=None if jd else "判定未完成")
        self.step("coverage", "覆盖表", self.coverage, blocked=no_snap)
        self.step("work", "工作汇报", self.work)
        # O12
        return self.report()

    # ---------- O12 报告 ----------
    def report(self):
        st, steps = self.state, self.state["steps"]
        date = st["started"][:10]
        fin = now()
        g = lambda k: (steps.get(k) or {}).get("data") or {}
        models = sorted({(s.get("data") or {}).get("answer_model") for k, s in steps.items() if k.startswith(("pos:", "neg:"))} - {None})
        rep = {"date": date, "started": st["started"], "finished": fin.isoformat(), "since": st["since"], "until": st["until"],
               "since_src": st["since_src"], "secs": round((fin - datetime.datetime.fromisoformat(st["started"])).total_seconds()),
               "resumed": st["resumed"], "codex_answer_model": self.answer_model(), "answer_models_seen": models,
               "n": self.a.n, "only": self.a.only, "no_commit": self.a.no_commit,
               "preflight": st.get("preflight"), "steps": {k: {x: v.get(x) for x in ("title", "status", "reason", "secs")} for k, v in steps.items()},
               "reverse_targets": st.get("reverse_targets", {}), "real_targets": st.get("real_targets", {}),
               "verdicts": g("judge").get("verdicts", {}), "reverse": g("judge").get("reverse", {}), "prev_date": g("judge").get("prev_date"),
               "todo": g("judge").get("todo", []), "promote": g("promote").get("rows", []), "verify": g("verify").get("rows", []),
               "coverage": g("coverage").get("rows", []), "rate_by_rule": g("coverage").get("rate_by_rule", {}),
               "coverage_q": g("coverage").get("questions", []),
               "hooks": {k.split(":")[1]: s.get("data", {}).get("results", []) for k, s in steps.items() if k.startswith("hooks:")},
               "work": g("work")}
        bad = [v["title"] for v in steps.values() if v.get("status") in ("出错", "未跑")]
        rep["incomplete"] = bad
        out = self.dir if self.a.no_commit else PRIVATE / "personal/closeday"
        out.mkdir(parents=True, exist_ok=True)
        stem = date + ("-部分" if self.a.only else "")  # --only 不覆盖全量日报（S17）
        hp, jp = out / f"{stem}.html", out / f"{stem}.json"
        hp.write_text(render(rep), encoding="utf-8")
        r = subprocess.run([sys.executable, "-I", str(PUBLIC / "global/engine/docs/theme.py"), str(hp)], capture_output=True, text=True)
        if r.returncode:
            self.say("套主题失败：", r.stderr.strip()[-300:])
        rep["complete"] = not bad and not self.a.only  # 全部步骤完成的全量跑才记完成，下次起点才后移（S16、S17）
        rep["html"] = str(hp)
        dump(jp, rep)
        st["finished"] = rep["complete"] or bool(self.a.only)  # 全量跑没完成：不结束本轮，下次续跑补做
        st["report"] = str(jp); self.save()
        self.say("报告", jp)
        if not self.a.no_commit:  # 本轮结果 JSON 入库（S25）：两仓 eval/结果 下未入库的文件
            for name, (repo, eval_rel) in REPOS.items():
                new = [l[3:] for l in git(repo, "-c", "core.quotePath=false", "status", "--porcelain", "--untracked-files=all", "--", f"{eval_rel}/结果").stdout.splitlines() if l.startswith("??")]
                if new:
                    git(repo, "add", "--", *new)
                    c = git(repo, "commit", "-m", f"closeday：{date} 结果入库 {len(new)} 个\n\n{COAUTHOR}\n", "--", *new)
                    self.say(f"{name}结果入库", "完成" if c.returncode == 0 else "失败：" + (c.stderr or c.stdout).strip()[-400:])
            rel = [str(hp.relative_to(PRIVATE)), str(jp.relative_to(PRIVATE))]
            git(PRIVATE, "add", "--", *rel)
            c = git(PRIVATE, "commit", "-m", f"closeday：{date} 报告\n\n{COAUTHOR}\n", "--", *rel)
            self.say("私有仓提交", "完成" if c.returncode == 0 else "失败：" + (c.stderr or c.stdout).strip()[-400:])
        (self.dir / "lock").unlink(missing_ok=True)
        print("REPORT", jp)
        return rep


# ---------- HTML ----------
E = html.escape
CLS = {"完成": "st-done", "过": "st-done", "挂": "st-done", "已转生效": "st-done", "已验证": "st-done", "保持待验证": "st-todo", "通": "st-done",
       "未跑": "st-todo", "保持草稿": "st-todo", "候选": "st-next", "跳过": "st-next",
       "出错": "st-bad", "不过": "st-bad", "由过变不过": "st-bad", "反跑未挂": "st-bad", "机制题不过": "st-bad", "归因不明": "st-next", "不通": "st-bad", "未挂": "st-bad"}


def table(head, rows):
    h = "".join(f"<th>{E(x)}</th>" for x in head)
    b = "".join("<tr>" + "".join(c if isinstance(c, Raw) else f"<td>{E(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>\n"


class Raw(str):
    pass


def st(v, extra=""):
    return Raw(f'<td class="{CLS.get(v, "")}">{E(v)}{E(extra)}</td>')


def render(r):
    o = ['<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width,initial-scale=1">\n',
         f"<title>closeday {E(r['date'])}</title>\n<style data-theme></style>\n</head>\n<body>\n<main>\n<article>\n",
         f"<h1>closeday {E(r['date'])}</h1>\n"]
    # 一 概况
    o.append("<h2>概况</h2>\n")
    o.append(f"<p>统计范围：{E(r['since'].replace('T', ' '))} ～ {E(r['until'].replace('T', ' '))}（{E(r['since_src'])}）。"
             f"用时 {r['secs'] // 60} 分 {r['secs'] % 60} 秒" + (f"（续跑 {r['resumed']} 次，含中断间隔）" if r["resumed"] else "") + "。</p>\n")
    o.append(f"<p>本轮 Codex 作答型号：<code>{E(r['codex_answer_model'])}</code>，结果不代表日常型号表现。每题 {r['n']} 遍，过 {need(r['n'])} 遍算过。"
             + (f"只跑：{E('、'.join(r['only']))}。" if r["only"] else "") + ("测试模式（--no-commit）：不转生效、不提交。" if r["no_commit"] else "") + "</p>\n")
    pf = r.get("preflight") or {}
    if r.get("incomplete"):
        o.append(f"<p><strong>本轮不完整</strong>：{E('、'.join(r['incomplete']))} 出错或未跑；不算一次完成，下次起点不后移，下次运行续跑补做。</p>\n")
    elif r.get("only"):
        o.append("<p><strong>部分跑（--only）</strong>：不算一次完成，不覆盖当天全量日报。</p>\n")
    o.append("<h3>预检</h3>\n" + table(["项", "结果", "说明"], [[k, st("通" if v["ok"] else "不通"), v["note"]] for k, v in pf.items()]))
    o.append("<h3>各步</h3>\n" + table(["步骤", "状态", "原因／说明", "用时（秒）"],
                                     [[v["title"], st(v["status"]), v.get("reason") or "", v.get("secs") if v.get("secs") is not None else ""] for v in r["steps"].values()]))
    # 二 要处理的
    o.append("<h2>要处理的</h2>\n")
    if r["todo"]:
        o.append(table(["类别", "规则", "题", "通过率", "答卷归档"],
                       [[st(t["cat"]), "、".join(t["rule"]), t["id"], t["rate"], Raw(f"<td><code>{E(t['archive'])}</code></td>")] for t in r["todo"]]))
        for t in r["todo"]:
            if not t["answers"]:
                continue
            o.append(f"<h3>{E(t['id'])}（{E(t['cat'])}）</h3>\n<p>{E(t['source'])}</p>\n")
            for a in t["answers"]:
                o.append(f"<p>第 {a['run']} 遍：{E(a['reason'])}</p>\n<pre>{E(a['answer'])}</pre>\n")
    else:
        o.append("<p>无。</p>\n")
    if not r.get("prev_date"):
        o.append("<p>由过变不过：无上次结果。</p>\n")
    miss = [v["title"] for k, v in r["steps"].items() if k.startswith(("pos:", "neg:")) and v["status"] != "完成"]
    if miss:
        o.append(f"<p>以下行为题步骤没跑完，本节不含其结果：{E('、'.join(miss))}（原因见概况）。</p>\n")
    # 三 转生效
    o.append("<h2>转生效</h2>\n")
    o.append(table(["题", "仓", "结果", "说明"], [[x["id"], x["repo"], st(x["result"]), x["why"]] for x in r["promote"]]) if r["promote"] else "<p>无。</p>\n")
    o.append("<h2>待验证转已验证</h2>\n")
    vr = r.get("verify") or []
    o.append(table(["仓", "页", "规则", "结果", "说明"], [[x["repo"], x["page"], x["rule"], st(x["result"]), x["why"]] for x in vr]) if vr else "<p>无。</p>\n")
    # 四 覆盖表
    o.append("<h2>覆盖表</h2>\n<p>未覆盖与悬空排在最前；「只有草稿」的规则不算已覆盖。通过率为本轮行为题正跑合计，过线按单题算，单题不过另列。</p>\n")
    o.append(table(["规则 ID", "挂几道题", "最近通过率", "变化", "不过的题"],
                   [[x["rule"] + (f"（{x['kind']}）" if x["kind"] else ""), x["count"], x["rate"], x["change"], x.get("bad", "")] for x in r["coverage"]])
             if r["coverage"] else "<p>覆盖表未出，见概况。</p>\n")
    if r.get("coverage_q"):
        o.append("<h3>逐题</h3>\n" + table(["题", "规则", "类型", "状态", "草稿天数", "本轮", "通过率"],
                 [[x["id"], x["rule"], x["type"], x["status"], "" if x["draft_days"] is None else x["draft_days"], st(x["verdict"]), x["rate"]] for x in r["coverage_q"]]))
    # 五 机制题
    o.append("<h2>机制题</h2>\n")
    rows = [[name, h["id"], h["rule"], "应拦" if h["expect_block"] else "应放"] + [st(h[c]["正跑"], "／" + h[c]["反跑"]) for c in ("claude", "codex")]
            for name, hs in r["hooks"].items() for h in hs]
    o.append(table(["仓", "题", "规则", "期望", "claude 正跑／反跑", "codex 正跑／反跑"], rows) if rows else "<p>无结果，见概况。</p>\n")
    # 六 前一天的工作
    o.append("<h2>前一天的工作</h2>\n")
    w = r.get("work") or {}
    for name, cs in (w.get("commits") or {}).items():
        o.append(f"<h3>{E(name)}提交</h3>\n" + (table(["提交", "时间", "说明"], [[c["hash"], c["date"], c["subject"]] for c in cs]) if cs else "<p>无。</p>\n"))
    o.append("<h3>修改规则表未到「已验证」的行</h3>\n")
    if w.get("pending"):
        for pg in w["pending"]:
            o.append(f"<h4>{E(pg['repo'])} {E(pg['page'])}</h4>\n" + table(["规则", "改什么", "来源", "状态"], [[x["rule"], x["what"], x["source"], x["status"]] for x in pg["rows"]]))
    else:
        o.append("<p>无。</p>\n" if w else "<p>工作汇报未出，见概况。</p>\n")
    o.append("</article>\n</main>\n</body>\n</html>\n")
    return "".join(o)


def main():
    ap = argparse.ArgumentParser(description="closeday：前一天的验收与汇报")
    ap.add_argument("--only", nargs="*", help="只跑这些题号")
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--no-commit", action="store_true", help="测试：不转生效、不提交，报告写到本轮目录")
    Run(ap.parse_args()).go()


if __name__ == "__main__":
    main()
