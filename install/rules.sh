#!/bin/sh
# 通用规则加载入口安装（macOS）：本机 Claude、Codex 的全局指令与用户级钩子都指向 SAI。可重复运行。
# 用法：install/rules.sh          安装或修复
#       install/rules.sh --check  只查入口软链（全局指令两条、技能两边），不改；有问题退出码 1，修法是不带参数重跑
#   目标根缺省为 $HOME，可用环境变量 SAI_LINK_HOME 指定（下文 ~ 均指目标根）。
#   私有仓缺省为公开仓同级的 SAI-private，可用环境变量 SAI_PRIVATE 指定。
# 做三件事：
#   1. 软链 ~/.claude/CLAUDE.md、~/.codex/AGENTS.md → 私有仓 personal/docs/规格/偏好/全局偏好.md
#      已存在且不是同一指向的，先改名备份为 <原名>.bak-<时间戳>
#   2. ~/.claude/settings.json 的 hooks：按 global/engine/hooks/user-hooks.json 每个事件登记一条 run.py <事件>
#   3. ~/.codex/hooks.json：同上，命令带 --client codex
#   4. 各层技能根（公开仓 global/skills、私有仓 personal/skills 与 projects/*/skills，《技能规格》J3）下
#      每个技能软链到 ~/.claude/skills/<名> 和 ~/.codex/skills/<名>（技能 eval S4）；不同层同名的报错、都不装；
#      SKILL.md 带 <!-- sai-skill-retired --> 的退役技能不装，已有的软链删掉
#      已是指向同一目录的软链（大小写不同也算）不动；指向别处的软链直接换（软链不是数据，不备份，
#      备份名留在技能目录里会被当成技能加载）；同名的真实目录或文件不动，报出来由人处理。
#      指向各层技能根下已删技能的断链一并删掉。
#   2、3 先删掉指向 run.py 的旧条目（含旧规则仓的），保留其他钩子；改前备份 .bak-<时间戳>。
#   单条超时 = 该事件各脚本超时之和 + 5 秒（run.py 串行跑各脚本，留解释器启动余量）。
# Codex 钩子命令有变时，要在 Codex 的 /hooks 里重新信任一次，否则钩子静默不跑。
set -e
SAI="$(cd "$(dirname "$0")/.." && pwd)"
PRIVATE="${SAI_PRIVATE:-$(dirname "$SAI")/SAI-private}"
PREF="$PRIVATE/personal/docs/规格/偏好/全局偏好.md"
TS="$(date +%Y%m%d-%H%M%S)"
H="${SAI_LINK_HOME:-$HOME}"  # 软链与钩子登记的目标根；真跑夹具设它指夹具内目录，不碰本机家目录

[ -f "$PREF" ] || { echo "找不到全局偏好：$PREF" >&2; exit 1; }

# 列出各层技能目录：每行「状态 目录」，状态为 live（要装）、retired（退役）、dup（不同层同名）
skill_dirs() {
  for d in "$SAI"/global/skills/*/ "$PRIVATE"/personal/skills/*/ "$PRIVATE"/projects/*/skills/*/; do
    [ -f "$d/SKILL.md" ] && echo "${d%/}"
  done | awk -F/ '{n=$NF; c[n]++; p[NR]=$0; k[NR]=n} END{for(i=1;i<=NR;i++) print (c[k[i]]>1?"dup":"ok"), p[i]}' |
  while read -r st d; do
    if [ "$st" = ok ] && grep -q '<!-- sai-skill-retired -->' "$d/SKILL.md"; then st=retired; fi
    [ "$st" = ok ] && st=live
    echo "$st $d"
  done
}

if [ "$1" = "--check" ]; then
  bad=0
  for dst in "$H/.claude/CLAUDE.md" "$H/.codex/AGENTS.md"; do
    if [ ! -L "$dst" ] || [ "$(readlink "$dst")" != "$PREF" ]; then echo "入口软链不对：$dst（应指向 $PREF）"; bad=1; fi
  done
  skill_dirs | while read -r st src; do
    name="$(basename "$src")"
    if [ "$st" = dup ]; then echo "技能同名（不同层）：${src}"; echo x; fi
    for dst in "$H/.claude/skills/$name" "$H/.codex/skills/$name"; do
      same=0
      if [ -L "$dst" ] && [ "$(cd "$dst" 2>/dev/null && pwd -P)" = "$(cd "$src" && pwd -P)" ]; then same=1; fi
      if [ "$st" = dup ]; then
        if [ "$same" = 1 ]; then echo "同名冲突的技能仍有软链：${dst}"; fi
      elif [ "$st" = retired ]; then
        if [ "$same" = 1 ]; then echo "退役技能仍有软链：${dst}"; echo x; fi
      elif [ "$same" = 0 ]; then
        echo "技能软链缺失或指错：${dst}"; echo x
      fi
    done
  done > "${TMPDIR:-/tmp}/rules-check-$$"
  grep -v '^x$' "${TMPDIR:-/tmp}/rules-check-$$" || true
  grep -q '^x$' "${TMPDIR:-/tmp}/rules-check-$$" && bad=1
  rm -f "${TMPDIR:-/tmp}/rules-check-$$"
  for dst in "$H"/.claude/skills/* "$H"/.codex/skills/*; do
    if [ -L "$dst" ] && [ ! -e "$dst" ]; then echo "断开的软链：$dst → $(readlink "$dst")"; bad=1; fi
  done
  [ "$bad" = 0 ] && echo "入口软链检查：正常"
  exit "$bad"
fi

link() {  # link <源> <目标>
  if [ -L "$2" ] && [ "$(readlink "$2")" = "$1" ]; then
    echo "不变 $2"; return
  fi
  if [ -e "$2" ] || [ -L "$2" ]; then mv "$2" "$2.bak-$TS"; fi
  mkdir -p "$(dirname "$2")"
  ln -s "$1" "$2"
  echo "软链 $2 → $1"
}

link "$PREF" "$H/.claude/CLAUDE.md"
link "$PREF" "$H/.codex/AGENTS.md"

DUPFLAG="${TMPDIR:-/tmp}/rules-dup-$$"; rm -f "$DUPFLAG"
skill_dirs | while read -r st src; do
  name="$(basename "$src")"
  if [ "$st" = dup ] || [ "$st" = retired ]; then
    for dst in "$H/.claude/skills/$name" "$H/.codex/skills/$name"; do
      if [ -L "$dst" ] && [ "$(cd "$dst" 2>/dev/null && pwd -P)" = "$(cd "$src" && pwd -P)" ]; then rm "$dst"; echo "删技能软链（${st}） ${dst}"; fi
    done
  fi
  if [ "$st" = dup ]; then echo "跳过 ${src}：不同层有同名技能，请改名" >&2; : > "$DUPFLAG"; continue; fi
  if [ "$st" = retired ]; then
    for dst in "$H/.claude/skills/$name" "$H/.codex/skills/$name"; do
      :
    done
    continue
  fi
  for dst in "$H/.claude/skills/$name" "$H/.codex/skills/$name"; do
    if [ -L "$dst" ]; then
      if [ "$(cd "$dst" 2>/dev/null && pwd -P)" = "$(cd "$src" && pwd -P)" ]; then echo "不变 $dst"; continue; fi
      rm "$dst"
    elif [ -e "$dst" ]; then
      echo "跳过 ${dst}：已有同名真实目录或文件，请人工处理" >&2; continue
    fi
    mkdir -p "$(dirname "$dst")"
    ln -s "$src" "$dst"
    echo "软链 $dst → $src"
  done
done

for dst in "$H"/.claude/skills/* "$H"/.codex/skills/*; do
  if [ -L "$dst" ] && [ ! -e "$dst" ]; then
    case "$(readlink "$dst")" in
      "$SAI"/global/skills/*|"$PRIVATE"/personal/skills/*|"$PRIVATE"/projects/*/skills/*) rm "$dst"; echo "删断链 $dst" ;;
      *) echo "断开的软链不归 SAI，未动：$dst" >&2 ;;
    esac
  fi
done

SAI="$SAI" TS="$TS" H="$H" python3 -I - <<'PY'
import json, os
from pathlib import Path

sai, ts, home = os.environ["SAI"], os.environ["TS"], str(Path.home())
root = Path(os.environ["H"])
run = os.path.join(sai, "global/engine/hooks/run.py")
if run.startswith(home + "/"):
    run = "$HOME" + run[len(home):]
reg = json.loads(Path(sai, "global/engine/hooks/user-hooks.json").read_text(encoding="utf-8"))["hooks"]
events = list(dict.fromkeys(r["event"] for r in reg))
tmo = {e: sum(r.get("timeout", 5) for r in reg if r["event"] == e) + 5 for e in events}


def install(path: Path, suffix: str):
    old_text = path.read_text(encoding="utf-8") if path.is_file() else ""
    cfg = json.loads(old_text) if old_text.strip() else {}
    hooks = cfg.setdefault("hooks", {})
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            g["hooks"] = [h for h in g.get("hooks", []) if "/hooks/run.py" not in h.get("command", "")]
            if g["hooks"]:
                groups.append(g)
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    for ev in events:
        hooks.setdefault(ev, []).append({"hooks": [{"type": "command",
            "command": f'python3 -I "{run}" {ev}{suffix}', "timeout": tmo[ev]}]})
    new_text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    if new_text == old_text:
        print(f"不变 {path}")
        return
    if old_text:
        path.with_name(f"{path.name}.bak-{ts}").write_text(old_text, encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text, encoding="utf-8")
    print(f"写入 {path}" + ("（Codex 里 /hooks 重新信任一次）" if suffix else ""))


install(root / ".claude/settings.json", "")
install(root / ".codex/hooks.json", " --client codex")
PY

if [ -f "$DUPFLAG" ]; then rm -f "$DUPFLAG"; echo "有不同层同名的技能没装，改名后重跑" >&2; exit 1; fi
