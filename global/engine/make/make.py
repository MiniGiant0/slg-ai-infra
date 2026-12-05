"""制作单脚本：建单、取基线、批准、写凭据、校验、撤回、落地闸门（《技能规格》J2，《规则规格》Z5）。

字段与前缀不在本文件定义：制作单字段读《技能规格》的 data-schema="制作单" 表，复核记录读 data-schema="复核记录" 表。
子命令：
  new     --repo 仓 --request 文本 [--choice 现在改|先记]   建单，打印路径
  check   单                                              按 status 校验，有错退出码 1
  base    单                                              给 files 补 head、start（已有值不动；暂存区须等于 HEAD；start 写入对象库供撤回）
  approve 单 --kind 种类 --ref 依据                         重核暂存区，算 digest，写 approval，status 已批准
  verify  单                                              改源前核工作区：有 done 的须等于 done，没有的须等于 start；不等即冲突
  mark    单                                              改源、刷新题后记各文件本次写入的 blob 到 done（写入对象库）
  reopen  单                                              提交检测不过、修复不出批准范围时：取消本单文件的暂存，清 landed，status 回已批准
  land    单                                              须已批准；按工作区记各文件 blob 进 landed，status 已落地
  revert  单                                              当前内容等于 done 或 landed 记的本次写入值才恢复到 start（null 即删）并取消暂存；
                                                          全部恢复则 status 作废，有没恢复的则 status 阻塞、退出码 1
  gate    --repo 仓                                       提交检查：本次索引里改到受管文件的，须有同次暂存、已落地且一致的制作单
  selftest                                                提交检查的夹具自测（《规则规格》Z3）：闸门与步骤协议的正例拦、反例放；rulecheck 每次都跑
"""
from __future__ import annotations  # 注解不求值：系统 python3（3.9）也能导入（pre-commit 用 PATH 上的 python3）

import argparse, datetime, hashlib, html, json, os, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve()
PUBLIC = Path(os.environ.get("SAI_HOME") or HERE.parents[3]).resolve()
PRIVATE = Path(os.environ.get("SAI_PRIVATE") or PUBLIC.parent / "SAI-private").resolve()
SPEC = "docs/设计/仓库与文档/技能规格.html"
ORDER = ["建单", "待批准", "已批准", "已落地"]
MAKE_DIR = {"SAI": "global/制作", "SAI-private": "personal/制作"}
DIGEST_KEYS = ("classify", "items", "skills", "executors", "questions")
PLAN_DIRS = {"搭建", "任务方案页", "规则方案页", "错误闭环方案"}
THEME = re.compile(r"<(style|script) data-theme>.*?</\1>", re.S)


# ---------- 规格表 ----------
def schema_table(name: str, public: Path = PUBLIC):
    """读《技能规格》里 data-schema=name 的表：[(字段路径, 类型, 取值, 必填起)]。"""
    t = (public / SPEC).read_text(encoding="utf-8")
    m = re.search(rf'<table data-schema="{re.escape(name)}">(.*?)</table>', t, re.S)
    if not m:
        sys.exit(f"《技能规格》缺 data-schema=\"{name}\" 表")
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<td>(.*?)</td>", tr, re.S)]
        if cells:
            rows.append(tuple(cells[:4]))
    return rows


def enum_of(values: str):
    return set(values.split("｜")) if "｜" in values else None


# ---------- git ----------
GIT_VARS = ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE")


def env_for(repo: Path):
    """git 钩子里的 GIT_INDEX_FILE 等只属于正在提交的仓（部分提交时是临时索引）；对别的仓（自测临时仓、另一仓）调 git 时去掉。"""
    env = dict(os.environ)
    idx = env.get("GIT_INDEX_FILE")
    if idx:
        clean = {k: v for k, v in env.items() if k not in GIT_VARS}
        gd = subprocess.run(["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, env=clean).stdout.strip()
        ip = Path(idx) if Path(idx).is_absolute() else Path.cwd() / idx
        if not gd or not ip.resolve().is_relative_to(Path(gd).resolve()):
            return clean
    return env


def git(repo: Path, *a, check=True, raw=False):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, env=env_for(repo))
    if check and r.returncode:
        sys.exit(f"git {' '.join(a)} 失败：{r.stderr.decode(errors='replace').strip()}")
    return r.stdout if raw else r.stdout.decode().strip()


def rev(repo: Path, spec: str):
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", spec], capture_output=True, text=True, env=env_for(repo))
    return r.stdout.strip() or None


def work_blob(repo: Path, path: str, write=False):
    p = repo / path
    if not p.exists():
        return None
    return git(repo, "hash-object", *(["-w"] if write else []), "--", path)


def repo_of(name: str) -> Path:
    return {"SAI": PUBLIC, "SAI-private": PRIVATE}[name]


def repo_name(repo: Path) -> str:
    """按仓的层根认：有 personal/ 的是私有仓，其余按公开仓（含夹具、自测临时仓）。"""
    repo = repo.resolve()
    return "SAI-private" if repo == PRIVATE or (repo / "personal").is_dir() else "SAI"


# ---------- 校验 ----------
def walk(d, path):
    """按 a[].b 路径取出全部值；缺的返回 (False, None)。"""
    parts = path.replace("[]", ".[]").split(".")
    out = [(True, d)]
    for p in parts:
        nxt = []
        for ok, v in out:
            if not ok and p != "[]":
                nxt.append((False, None)); continue
            if p == "[]":
                if ok and isinstance(v, list):
                    nxt.extend((True, x) for x in v)
            elif isinstance(v, dict):
                nxt.append((p in v, v.get(p)))
            else:
                nxt.append((False, None))
        out = nxt
    return out


TYPES = {"str": str, "list": list, "obj": dict, "bool": bool}


def digest(d) -> str:
    body = {k: d.get(k) or [] for k in DIGEST_KEYS}
    body["files"] = [{"path": f.get("path"), "act": f.get("act")} for f in d.get("files") or []]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def check(d, public: Path = PUBLIC) -> list[str]:
    """按《技能规格》J2 字段表校验一张制作单；public 指读哪份规格（提交检查读暂存区快照）。"""
    errs = []
    status = d.get("status")
    rank = ORDER.index(status) if status in ORDER else 0
    for path, typ, values, req in schema_table("制作单", public):
        need = req in ORDER and ORDER.index(req) <= rank
        if path == "blocked" and status == "阻塞":
            need = True
        for present, v in walk(d, path):
            if not present:
                if need:
                    errs.append(f"缺 {path}")
                continue
            if typ == "blob":
                if v is not None and not (isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", v)):
                    errs.append(f"{path} 不是 blob 或 null：{v!r}")
                continue
            if not isinstance(v, TYPES[typ]):
                errs.append(f"{path} 应为 {typ}：{v!r}"); continue
            if need and typ in ("str", "list") and not v and path not in ("items[].old", "items[].new"):
                errs.append(f"{path} 为空")
            e = enum_of(values)
            if e and isinstance(v, str) and v not in e:
                errs.append(f"{path} 取值 {v!r} 不在 {'｜'.join(sorted(e))}")
    if not re.fullmatch(r"MK-\d{8}-\d{2}", str(d.get("id", ""))):
        errs.append(f"id 格式不对：{d.get('id')!r}")
    objs = [c.get("obj") for c in d.get("classify") or []]
    if len(objs) != len(set(objs)):
        errs.append("classify 的 obj 有重复")
    for k in ("analysis", "items", "skills", "executors", "questions"):
        for x in d.get(k) or []:
            if isinstance(x, dict) and x.get("obj") not in objs:
                errs.append(f"{k} 的 obj {x.get('obj')!r} 不在 classify")
    if rank >= 1 and status in ORDER:
        seen = {x.get("obj") for x in d.get("analysis") or [] if isinstance(x, dict)}
        changed = {x.get("obj") for k in ("items", "skills", "executors", "questions") for x in d.get(k) or [] if isinstance(x, dict)}
        for o in objs:
            if o not in seen:
                errs.append(f"classify 的 {o} 没有 analysis")
            if o not in changed:
                errs.append(f"classify 的 {o} 不在任何改动表（items、skills、executors、questions）")
    paths = [f.get("path") for f in d.get("files") or [] if isinstance(f, dict)]
    if len(paths) != len(set(paths)):
        errs.append("files 的 path 有重复")
    if status in ("已批准", "已落地") and (d.get("approval") or {}).get("digest") != digest(d):
        errs.append("approval.digest 与单内现有内容不符：批准后改过范围，要重新批准")
    if status == "已落地":
        lp = [f.get("path") for f in (d.get("landed") or {}).get("files") or []]
        if sorted(lp) != sorted(paths):
            errs.append("landed.files 与 files 不一一对应")
    return errs


# ---------- 子命令 ----------
def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def save(p: Path, d):
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def today():
    return datetime.date.today().isoformat()


def cmd_new(a):
    day = datetime.date.today().strftime("%Y%m%d")
    n = 0
    for name, rel in MAKE_DIR.items():
        for f in (repo_of(name) / rel).glob(f"MK-{day}-*.json"):
            n = max(n, int(f.stem.rsplit("-", 1)[1]))
    mid = a.id or f"MK-{day}-{n + 1:02d}"
    out = repo_of(a.repo) / MAKE_DIR[a.repo] / f"{mid}.json"
    if out.exists():
        sys.exit(f"已存在：{out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    save(out, {"id": mid, "repo": a.repo, "request": a.request, "choice": a.choice, "status": "建单", "classify": []})
    print(out)


def cmd_check(a):
    d = load(Path(a.file))
    errs = check(d)
    for e in errs:
        print("制作单不合格：" + e)
    if not errs:
        print(f"制作单合格：{d.get('id')}（{d.get('status')}）")
    return 1 if errs else 0


def cmd_base(a):
    p = Path(a.file); d = load(p); repo = repo_of(d["repo"])
    bad = []
    for f in d.get("files") or []:
        if "head" not in f:
            head = rev(repo, f"HEAD:{f['path']}")
            if rev(repo, f":{f['path']}") != head:
                bad.append(f"{f['path']}：暂存区与 HEAD 不同，可能有别人暂存的改动"); continue
            f["head"] = head
        if "start" not in f:
            f["start"] = work_blob(repo, f["path"], write=True)
            if f["start"] != f["head"]:
                print(f"注意：{f['path']} 工作区与 HEAD 不同，须是 request 里说明的用户直改")
    save(p, d)
    for b in bad:
        print("停：" + b)
    return 1 if bad else 0


def index_drift(repo: Path, d):
    """批准、写凭据前重核：files 里已取基线的文件，暂存区仍须等于 head（本次还没暂存任何东西）。"""
    return [f"{f['path']}：暂存区与批准时 HEAD 不同" for f in d.get("files") or []
            if "head" in f and rev(repo, f":{f['path']}") != f["head"]]


def cmd_approve(a):
    p = Path(a.file); d = load(p)
    drift = index_drift(repo_of(d["repo"]), d)
    if drift:
        for e in drift:
            print("停：" + e)
        return 1
    repo = repo_of(d["repo"])
    bad = [f"{f['path']}：{k} {f[k]} 不是本仓库里的 blob" for f in d.get("files") or [] for k in ("head", "start")
           if f.get(k) and git(repo, "cat-file", "-t", f[k], check=False) != "blob"]
    if bad:
        for e in bad:
            print("停：" + e)
        return 1
    d["approval"] = {"kind": a.kind, "ref": a.ref, "date": today(), "digest": digest(d)}
    d["status"] = "已批准"
    errs = check(d)
    if errs:
        for e in errs:
            print("制作单不合格：" + e)
        return 1
    save(p, d); print(f"已批准：{d['id']}")
    return 0


def cmd_verify(a):
    d = load(Path(a.file)); repo = repo_of(d["repo"]); bad = []
    for f in d.get("files") or []:
        want = f["done"] if "done" in f else f.get("start")
        if "start" in f and work_blob(repo, f["path"]) != want:
            bad.append(f"{f['path']}：工作区不等于{'本次上轮写入值' if 'done' in f else '开工时'}，有别人在改或批准依据已过期")
    for b in bad:
        print("冲突：" + b)
    return 1 if bad else 0


def cmd_mark(a):
    p = Path(a.file); d = load(p); repo = repo_of(d["repo"])
    for f in d.get("files") or []:
        f["done"] = work_blob(repo, f["path"], write=True)
    save(p, d); print(f"已记本次写入：{d['id']}")
    return 0


def cmd_reopen(a):
    p = Path(a.file); d = load(p); repo = repo_of(d["repo"])
    if d.get("status") not in ("已落地", "已批准"):
        print(f"停：status 是 {d.get('status')}，只有已批准、已落地的单能退回"); return 1
    for f in d.get("files") or []:
        if "head" in f and rev(repo, f":{f['path']}") != f["head"]:
            git(repo, "reset", "-q", "--", f["path"], check=False)
    sheet = p.resolve().relative_to(repo) if p.resolve().is_relative_to(repo) else None
    if sheet:
        git(repo, "reset", "-q", "--", str(sheet), check=False)
    d.pop("landed", None); d["status"] = "已批准"
    save(p, d); print(f"已退回已批准：{d['id']}；回 make-land 第 3 步改，再写凭据")
    return 0


def cmd_land(a):
    p = Path(a.file); d = load(p); repo = repo_of(d["repo"])
    if d.get("status") != "已批准":
        print(f"停：status 是 {d.get('status')}，只有已批准的单能写凭据"); return 1
    d["landed"] = {"date": today(), "files": [{"path": f["path"], "blob": work_blob(repo, f["path"], write=True)} for f in d["files"]]}
    d["status"] = "已落地"
    errs = check(d)
    for f in d["files"]:
        b = next(x["blob"] for x in d["landed"]["files"] if x["path"] == f["path"])
        if (f["act"] == "删") != (b is None):
            errs.append(f"{f['path']} 动作是{f['act']}，工作区{'不存在' if b is None else '存在'}")
    if errs:
        for e in errs:
            print("制作单不合格：" + e)
        return 1
    save(p, d); print(f"已落地：{d['id']}")
    return 0


def cmd_revert(a):
    p = Path(a.file); d = load(p); repo = repo_of(d["repo"])
    landed = {x["path"]: x["blob"] for x in (d.get("landed") or {}).get("files") or []}
    left = []
    for f in d.get("files") or []:
        if "start" not in f:
            continue
        cur = work_blob(repo, f["path"])
        if cur != f["start"]:
            written = {f.get("done", "-"), landed.get(f["path"], "-")} - {"-"}
            if cur not in written:
                left.append(f"{f['path']}：当前内容不是本次写入的（没有 done／landed 记录，或有别人在改），不覆盖"); continue
            target = repo / f["path"]
            if f["start"] is None:
                target.unlink(missing_ok=True)
            else:
                if git(repo, "cat-file", "-t", f["start"], check=False) != "blob":
                    left.append(f"{f['path']}：start 不是库里的 blob，没法恢复"); continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(git(repo, "cat-file", "blob", f["start"], raw=True))
            print(f"已恢复：{f['path']}")
        if "head" in f and rev(repo, f":{f['path']}") != f["head"]:
            git(repo, "reset", "-q", "--", f["path"], check=False)
            if rev(repo, f":{f['path']}") != f["head"]:
                left.append(f"{f['path']}：取消暂存后暂存区仍不等于 head")
    if left:
        d["status"] = "阻塞"; d["blocked"] = "撤回未完成：" + "；".join(left)
        for e in left:
            print("停：" + e)
    else:
        d["status"] = "作废"
    save(p, d)
    return 1 if left else 0


# ---------- 落地闸门 ----------
def show(repo: Path, spec: str):
    r = subprocess.run(["git", "-C", str(repo), "show", spec], capture_output=True, env=env_for(repo))
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def qcontent(text):
    if text is None:
        return {}
    try:
        qs = json.loads(text)
    except ValueError:
        return {"?": text}
    out = {}
    for q in qs if isinstance(qs, list) else []:
        if isinstance(q, dict):
            out[q.get("id")] = json.dumps({k: v for k, v in q.items() if k not in ("basis", "status", "history")}, ensure_ascii=False, sort_keys=True)
    return out


def governed(path: str, old, new) -> str | None:
    """返回受管类别；不受管或只改了不算数的部分时返回 None。"""
    parts = Path(path).parts
    if "__pycache__" in parts:
        return None
    if path.startswith((".githooks/", "global/engine/hooks/", "install/", "global/engine/make/")) or path in (
            "global/engine/eval/rulecheck.py", "global/engine/eval/fp.py", "global/engine/eval/hooks.py"):
        return "执行器"
    if re.match(r"(global|personal|projects/[^/]+)/skills/", path):
        return "技能"
    if re.match(r"(global|personal|projects/[^/]+)/eval/题/[^/]+\.json$", path):
        return "题内容" if qcontent(old) != qcontent(new) else None
    if path.endswith(".html"):
        strip = lambda t: THEME.sub("", t) if t is not None else None
        both = " ".join(t for t in (old, new) if t)
        if strip(old) == strip(new):
            return None
        if re.search(r'<meta name="sai-export" content="[^"]*/skills/', both):
            return "技能"
        in_docs = re.match(r"(docs|personal/docs|projects/[^/]+/docs)/设计/", path)
        if in_docs and not (set(parts) & PLAN_DIRS) and re.search(r'data-(id|retired)="', both):
            return "规则页"
    return None


def gate_errors(repo: Path, public: Path = PUBLIC) -> list[str]:
    """落地闸门（《规则规格》Z5）：本次索引里改到受管文件的，须有同次暂存、已落地且一致的制作单。"""
    repo = repo.resolve()
    base = "HEAD" if rev(repo, "HEAD") else "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # 首次提交对空树比较
    r = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--name-status", "--no-renames", "-z", base],
                       capture_output=True, env=env_for(repo))
    if r.returncode:
        return [f"读不出本次提交的改动（git diff 失败）：{r.stderr.decode(errors='replace').strip()}"]
    tok = r.stdout.decode("utf-8").split("\0")
    changes = {tok[i + 1]: tok[i][0] for i in range(0, len(tok) - 1, 2) if tok[i]}
    mk_dir = MAKE_DIR[repo_name(repo)]
    sheets, errs = [], []
    for path, st in changes.items():
        if path.startswith(mk_dir + "/") and path.endswith(".json") and st != "D":
            try:
                sheets.append((path, json.loads(show(repo, f":{path}"))))
            except (ValueError, TypeError):
                errs.append(f"制作单 {path} 不是合法 JSON")
    for path, d in sheets:
        errs += [f"制作单 {path}：{e}" for e in check(d, public)]
    act = {"A": "增", "D": "删", "M": "改", "T": "改"}
    for path, st in sorted(changes.items()):
        old = show(repo, f"{base}:{path}") if st != "A" else None
        new = show(repo, f":{path}") if st != "D" else None
        kind = governed(path, old, new)
        if not kind:
            continue
        blob = rev(repo, f":{path}") if st != "D" else None
        ok = False
        for _, d in sheets:
            if d.get("status") != "已落地":
                continue
            f = next((x for x in d.get("files") or [] if x.get("path") == path), None)
            lb = next((x for x in (d.get("landed") or {}).get("files") or [] if x.get("path") == path), None)
            if f and lb and f.get("act") == act.get(st) and lb.get("blob") == blob:
                ok = True; break
        if not ok:
            errs.append(f"{kind} {path}（{act.get(st, st)}）没有同次暂存、已落地且 blob 一致的制作单（《规则规格》Z5；走 rule-change → make-land）")
    return errs


def cmd_gate(a):
    errs = gate_errors(Path(a.repo))
    for e in errs:
        print("闸门：" + e)
    return 1 if errs else 0


SELF_SHEET = {"repo": "SAI", "request": "自测", "choice": "现在改", "status": "待批准",
              "classify": [{"obj": "F9", "kind": "条文", "act": "改", "layer": "通用", "path": "docs/设计/宪章/测.html"}],
              "analysis": [{"obj": "F9", "text": "自测"}],
              "items": [{"obj": "F9", "rule": "F9", "page": "docs/设计/宪章/测.html", "act": "改", "old": "旧", "new": "新"}],
              "files": [{"path": "docs/设计/宪章/测.html", "act": "改"}]}


def selftest(public: Path = PUBLIC) -> list[str]:
    """在临时仓里跑闸门与步骤协议的正反例；返回不符合预期的项。"""
    import shutil, tempfile
    sys.path.insert(0, str(HERE.parents[1] / "eval"))
    import rulecheck as rc
    fails = []
    clean = {k: v for k, v in os.environ.items() if k not in GIT_VARS}
    with tempfile.TemporaryDirectory(prefix="make-selftest-") as td:
        repo = Path(td) / "SAI"
        (repo / "docs/设计/宪章").mkdir(parents=True)
        (repo / "global/eval/题").mkdir(parents=True)
        page = repo / "docs/设计/宪章/测.html"
        page.write_text('<style data-theme>a</style><article data-export><p data-id="F9">旧</p></article>\n', encoding="utf-8")
        qf = repo / "global/eval/题/F9.json"
        qf.write_text(json.dumps([{"id": "Q-1", "rule": "F9", "input": {"user": "x"}, "status": "草稿", "history": []}]), encoding="utf-8")
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, check=True, env=clean)
        g("init", "-q"); g("add", "-A"); g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")

        def expect(label, want_block):
            errs = gate_errors(repo, public)
            if bool(errs) != want_block:
                fails.append(f"闸门 {label}：应{'拦' if want_block else '放'}，实际{'拦：' + errs[0] if errs else '放'}")
            g("reset", "-q")
            g("checkout", "-q", "--", ".")
            g("clean", "-qfd")

        page.write_text(page.read_text(encoding="utf-8").replace("<style data-theme>a</style>", "<style data-theme>b</style>"), encoding="utf-8")
        g("add", "-A"); expect("只改主题块", False)
        q = json.loads(qf.read_text(encoding="utf-8")); q[0]["status"] = "生效"; q[0]["history"].append({"date": "2026-01-01", "change": "c", "why": "w"})
        qf.write_text(json.dumps(q), encoding="utf-8"); g("add", "-A"); expect("题只改 status、history", False)
        q[0]["input"]["user"] = "y"; qf.write_text(json.dumps(q), encoding="utf-8"); g("add", "-A"); expect("题改内容无制作单", True)
        page.write_text(page.read_text(encoding="utf-8").replace("旧", "新"), encoding="utf-8"); g("add", "-A"); expect("规则页改正文无制作单", True)

        d = dict(SELF_SHEET, id="MK-20000101-01")
        d["files"] = [dict(f, head=rev(repo, f"HEAD:{f['path']}"), start=rev(repo, f"HEAD:{f['path']}")) for f in d["files"]]
        d["approval"] = {"kind": "用户回复", "ref": "回复1", "date": "2000-01-01", "digest": digest(d)}
        page.write_text(page.read_text(encoding="utf-8").replace("旧", "新"), encoding="utf-8")
        blob = git(repo, "hash-object", "-w", "--", "docs/设计/宪章/测.html")
        d["landed"] = {"date": "2000-01-01", "files": [{"path": "docs/设计/宪章/测.html", "blob": blob}]}
        d["status"] = "已落地"
        sheet = repo / "global/制作/MK-20000101-01.json"

        def put(x):
            sheet.parent.mkdir(parents=True, exist_ok=True)
            sheet.write_text(json.dumps(x, ensure_ascii=False), encoding="utf-8")
            page.write_text(page.read_text(encoding="utf-8").replace("旧", "新"), encoding="utf-8")
            g("add", "-A")
        put(d); expect("有一致的已落地制作单", False)
        put(d); page.write_text(page.read_text(encoding="utf-8") + "x", encoding="utf-8"); g("add", "-A"); expect("落地后又改了文件", True)
        x = json.loads(json.dumps(d)); x["items"][0]["new"] = "别的"; put(x); expect("批准后改了范围（digest 不符）", True)
        x = json.loads(json.dumps(d)); x["status"] = "已批准"; put(x); expect("制作单未落地", True)

        def kind_case(label, rel, content, want_kind):
            f = repo / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(content, encoding="utf-8")
            g("add", "-A")
            errs = gate_errors(repo, public)
            if not any(e.startswith(want_kind + " ") for e in errs):
                fails.append(f"闸门 {label}：应按「{want_kind}」拦，实际：{errs[:1] or '放'}")
            g("reset", "-q"); g("checkout", "-q", "--", "."); g("clean", "-qfd")
        kind_case("技能目录文件无制作单", "global/skills/甲/SKILL.md", "# 甲\n", "技能")
        kind_case("技能源 HTML 无制作单", "docs/设计/技能/甲.html",
                  '<meta name="sai-export" content="global/skills/甲/SKILL.md"><article data-export><p>x</p></article>\n', "技能")
        kind_case("执行器无制作单", "install/甲.sh", "echo\n", "执行器")
        kind_case("钩子无制作单", "global/engine/hooks/甲.py", "pass\n", "执行器")

        # 部分提交：钩子环境里的 GIT_INDEX_FILE 指向本仓临时索引，闸门要读它而不是主索引
        page.write_text(page.read_text(encoding="utf-8").replace("旧", "新"), encoding="utf-8")
        tmp_idx = repo / ".git" / "next-index-selftest"
        envi = dict(clean, GIT_INDEX_FILE=str(tmp_idx))
        subprocess.run(["git", "-C", str(repo), "read-tree", "HEAD"], env=envi, check=True)
        subprocess.run(["git", "-C", str(repo), "update-index", "--add", "--", "docs/设计/宪章/测.html"], env=envi, check=True)
        old = os.environ.get("GIT_INDEX_FILE"); os.environ["GIT_INDEX_FILE"] = str(tmp_idx)
        try:
            errs = gate_errors(repo, public)
        finally:
            os.environ.pop("GIT_INDEX_FILE") if old is None else os.environ.__setitem__("GIT_INDEX_FILE", old)
        if not any("测.html" in e for e in errs):
            fails.append(f"闸门 部分提交临时索引：应读临时索引并拦，实际：{errs[:1] or '放'}")
        g("checkout", "-q", "--", ".")

    with tempfile.TemporaryDirectory(prefix="make-selftest-priv-") as td:
        repo = Path(td) / "SAI-private"
        (repo / "personal/docs/设计/偏好").mkdir(parents=True)
        page = repo / "personal/docs/设计/偏好/测.html"
        page.write_text('<article data-export><p data-id="P99">旧</p></article>\n', encoding="utf-8")
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, check=True, env=clean)
        g("init", "-q"); g("add", "-A"); g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        page.write_text(page.read_text(encoding="utf-8").replace("旧", "新"), encoding="utf-8")
        d = dict(SELF_SHEET, id="MK-20000101-02", repo="SAI-private",
                 classify=[{"obj": "P99", "kind": "条文", "act": "改", "layer": "个人", "path": "personal/docs/设计/偏好/测.html"}],
                 analysis=[{"obj": "P99", "text": "自测"}],
                 items=[{"obj": "P99", "rule": "P99", "page": "personal/docs/设计/偏好/测.html", "act": "改", "old": "旧", "new": "新"}],
                 files=[{"path": "personal/docs/设计/偏好/测.html", "act": "改"}])
        h = rev(repo, "HEAD:personal/docs/设计/偏好/测.html")
        d["files"] = [dict(d["files"][0], head=h, start=h)]
        d["approval"] = {"kind": "用户回复", "ref": "回复1", "date": "2000-01-01", "digest": digest(d)}
        d["landed"] = {"date": "2000-01-01", "files": [{"path": "personal/docs/设计/偏好/测.html",
                                                        "blob": git(repo, "hash-object", "-w", "--", "personal/docs/设计/偏好/测.html")}]}
        d["status"] = "已落地"
        g("add", "-A")
        if not gate_errors(repo, public):
            fails.append("闸门 私有仓规则页无制作单：应拦，实际放")
        for label, rel, content in (("个人层技能目录", "personal/skills/甲/SKILL.md", "# 甲\n"),
                                    ("项目层技能目录", "projects/乙/skills/丙/SKILL.md", "# 丙\n"),
                                    ("个人层技能源", "personal/docs/设计/技能/甲.html",
                                     '<meta name="sai-export" content="personal/skills/甲/SKILL.md"><article data-export><p>x</p></article>\n')):
            f = repo / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(content, encoding="utf-8")
            g("add", "--", rel)
            errs = [e for e in gate_errors(repo, public) if rel in e]
            if not (errs and errs[0].startswith("技能 ")):
                fails.append(f"闸门 {label}无制作单：应按「技能」拦，实际：{errs[:1] or '放'}")
            g("rm", "-q", "--cached", "--", rel); f.unlink()
        sheet = repo / "personal/制作/MK-20000101-02.json"; sheet.parent.mkdir(parents=True)
        sheet.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8"); g("add", "-A")
        errs = gate_errors(repo, public)
        if errs:
            fails.append(f"闸门 私有仓有制作单（personal/制作）：应放，实际拦：{errs[0]}")

    md = "## 步骤\n\n1. **甲**\n  - 输入：〔外部〕用户\n  - 操作：做\n  - 输出：清单〔格式 J2〕\n  - 验证：看\n  - 时限：无\n2. **乙**\n  - 输入：{inp}\n  - 操作：做\n  - 输出：结果\n  - 验证：看\n  - 时限：{lim}\n"
    for label, inp, lim, want in (("输入对得上", "〔步1 清单〕", "无", False), ("输入指向不存在的产物", "〔步1 文件表〕", "无", True),
                                  ("缺时限栏", "〔步1 清单〕", "", True), ("引用下游步", "〔步2 结果〕", "无", True),
                                  ("输入没写来源", "用户给的清单", "无", True), ("来源写法不对", "〔第一步的清单〕", "无", True),
                                  ("一项有来源一项没有", "〔外部〕用户；未注明来源的另一个文件", "无", True),
                                  ("格式标记充当来源", "清单〔格式 J2〕", "无", True), ("未闭合的引用", "〔外部〕用户；〔步1 清单", "无", True),
                                  ("条件输入", "有清单时：〔步1 清单〕", "无", False)):
        st, probs = rc.parse_steps(md.format(inp=inp, lim=lim))
        errs = probs + rc.protocol_errors("自测", st, {"自测": st}, {"J2"})
        if bool(errs) != want:
            fails.append(f"步骤协议 {label}：应{'拦' if want else '放'}，实际{'拦：' + errs[0] if errs else '放'}")
    for label, text, want in (("步名没加粗", "## 步骤\n\n1. 甲\n  - 输入：〔外部〕x\n", True),
                              ("步号重复", md.format(inp="〔步1 清单〕", lim="无").replace("2. **乙**", "1. **乙**"), True),
                              ("产物重名", md.format(inp="〔步1 清单〕", lim="无").replace("输出：结果", "输出：清单"), True),
                              ("并列产物各带格式", md.format(inp="〔步1 乙表〕", lim="无").replace("输出：清单〔格式 J2〕", "输出：清单〔格式 J2〕、乙表〔格式 J2〕"), False)):
        st, probs = rc.parse_steps(text)
        errs = probs + rc.protocol_errors("自测", st, {"自测": st}, {"J2"})
        if bool(errs) != want:
            fails.append(f"步骤协议 {label}：应{'拦' if want else '放'}，实际{'拦：' + errs[0] if errs else '放'}")
    return fails


def cmd_selftest(a):
    fails = selftest()
    for f in fails:
        print("自测不符：" + f)
    if not fails:
        print("提交检查自测：全部符合")
    return 1 if fails else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("new"); s.add_argument("--repo", required=True, choices=list(MAKE_DIR)); s.add_argument("--request", required=True)
    s.add_argument("--choice", default="现在改", choices=["现在改", "先记"]); s.add_argument("--id")
    for c in ("check", "base", "verify", "mark", "reopen", "land", "revert"):
        sub.add_parser(c).add_argument("file")
    s = sub.add_parser("approve"); s.add_argument("file"); s.add_argument("--kind", required=True, choices=["用户回复", "整改定版", "交叉裁决"]); s.add_argument("--ref", required=True)
    sub.add_parser("gate").add_argument("--repo", required=True)
    sub.add_parser("selftest")
    a = ap.parse_args()
    return {"new": cmd_new, "check": cmd_check, "base": cmd_base, "approve": cmd_approve, "verify": cmd_verify, "mark": cmd_mark, "reopen": cmd_reopen, "land": cmd_land,
            "revert": cmd_revert, "gate": cmd_gate, "selftest": cmd_selftest}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
