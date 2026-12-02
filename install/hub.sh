#!/bin/sh
# 中台常驻：生成并加载 launchd 用户代理（macOS）。plist 在本机生成，不进仓库。
# 用法：install/hub.sh            安装或更新并启动
#       install/hub.sh uninstall  停止并删除
# 端口用环境变量 SAI_HUB_PORT 指定，缺省 3700；只绑 127.0.0.1。
set -e
LABEL=com.sai.hub
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SAI="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${SAI_HUB_PORT:-3700}"
PY="$(command -v python3)"
LOG="$HOME/Library/Logs/sai-hub.log"
UID_="$(id -u)"

launchctl bootout "gui/$UID_/$LABEL" 2>/dev/null || true
if [ "$1" = "uninstall" ]; then
  rm -f "$PLIST"
  echo "已停止并删除 ${LABEL}"
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string><string>-I</string>
    <string>$SAI/global/engine/hub/server.py</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
launchctl bootstrap "gui/$UID_" "$PLIST"
echo "已安装 ${LABEL}：http://127.0.0.1:${PORT}（日志 ${LOG}）"
