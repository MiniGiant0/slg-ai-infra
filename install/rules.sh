#!/bin/sh
# 通用规则加载入口安装（macOS）：本机 Claude、Codex 的全局指令与用户级钩子都指向 SAI。可重复运行。
# 用法：install/rules.sh          安装或修复
#       install/rules.sh --check  只查入口软链（全局指令两条、技能两边），不改；有问题退出码 1，修法是不带参数重跑
#   私有仓缺省为公开仓同级的 SAI-private，可用环境变量 SAI_PRIVATE 指定。
# 做三件事：
#   1. 软链 ~/.claude/CLAUDE.md、~/.codex/AGENTS.md → 私有仓 personal/docs/规格/偏好/全局偏好.md
#      已存在且不是同一指向的，先改名备份为 <原名>.bak-<时间戳>
#   2. ~/.claude/settings.json 的 hooks：按 global/engine/hooks/user-hooks.json 每个事件登记一条 run.py <事件>
#   3. ~/.codex/hooks.json：同上，命令带 --client codex
#   4. global/skills 下每个技能软链到 ~/.claude/skills/<名> 和 ~/.codex/skills/<名>（技能 eval S4）
#      已是指向同一目录的软链（大小写不同也算）不动；指向别处的软链直接换（软链不是数据，不备份，
#      备份名留在技能目录里会被当成技能加载）；同名的真实目录或文件不动，报出来由人处理。
#      指向 global/skills 下已删技能的断链一并删掉。
#   2、3 先删掉指向 run.py 的旧条目（含旧规则仓的），保留其他钩子；改前备份 .bak-<时间戳>。
#   单条超时 = 该事件各脚本超时之和 + 5 秒（run.py 串行跑各脚本，留解释器启动余量）。
# Codex 钩子命令有变时，要在 Codex 的 /hooks 里重新信任一次，否则钩子静默不跑。
set -e
SAI="$(cd "$(dirname "$0")/.." && pwd)"
PRIVATE="${SAI_PRIVATE:-$(dirname "$SAI")/SAI-private}"
PREF="$PRIVATE/personal/docs/规格/偏好/全局偏好.md"
TS="$(date +%Y%m%d-%H%M%S)"

[ -f "$PREF" ] || { echo "找不到全局偏好：$PREF" >&2; exit 1; }

if [ "$1" = "--check" ]; then
  bad=0
  for dst in "$HOME/.claude/CLAUDE.md" "$HOME/.codex/AGENTS.md"; do
    if [ ! -L "$dst" ] || [ "$(readlink "$dst")" != "$PREF" ]; then echo "入口软链不对：$dst（应指向 $PREF）"; bad=1; fi
  done
  for d in "$SAI"/global/skills/*/; do
    [ -f "$d/SKILL.md" ] || continue
    src="${d%/}"; name="$(basename "$src")"
    for dst in "$HOME/.claude/skills/$name" "$HOME/.codex/skills/$name"; do
      if [ ! -L "$dst" ] || [ "$(cd "$dst" 2>/dev/null && pwd -P)" != "$(cd "$src" && pwd -P)" ]; then echo "技能软链缺失或指错：$dst"; bad=1; fi
    done
  done
  for dst in "$HOME"/.claude/skills/* "$HOME"/.codex/skills/*; do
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

link "$PREF" "$HOME/.claude/CLAUDE.md"
link "$PREF" "$HOME/.codex/AGENTS.md"

for d in "$SAI"/global/skills/*/; do
  [ -f "$d/SKILL.md" ] || continue
  src="${d%/}"; name="$(basename "$src")"
  for dst in "$HOME/.claude/skills/$name" "$HOME/.codex/skills/$name"; do
    if [ -L "$dst" ]; then
      if [ "$(cd "$dst" 2>/dev/null && pwd -P)" = "$(cd "$src" && pwd -P)" ]; then echo "不变 $dst"; continue; fi
      rm "$dst"
    elif [ -e "$dst" ]; then
      echo "跳过 $dst：已有同名真实目录或文件，请人工处理" >&2; continue
    fi
    mkdir -p "$(dirname "$dst")"
    ln -s "$src" "$dst"
    echo "软链 $dst → $src"
  done
done

for dst in "$HOME"/.claude/skills/* "$HOME"/.codex/skills/*; do
  if [ -L "$dst" ] && [ ! -e "$dst" ]; then
    case "$(readlink "$dst")" in
      "$SAI"/global/skills/*) rm "$dst"; echo "删断链 $dst" ;;
      *) echo "断开的软链不归 SAI，未动：$dst" >&2 ;;
    esac
  fi
done

SAI="$SAI" TS="$TS" python3 -I - <<'PY'
import json, os
from pathlib import Path

sai, ts, home = os.environ["SAI"], os.environ["TS"], str(Path.home())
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


install(Path.home() / ".claude/settings.json", "")
install(Path.home() / ".codex/hooks.json", " --client codex")
PY
