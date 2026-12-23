#!/usr/bin/env bash
# macOS / Linux 后台启动，无窗口、无 Dock 图标
cd "$(dirname "$0")" || exit 1
nohup python3 daemon.py >/dev/null 2>&1 &
echo "PTTCalc 已在后台启动，日志见 $(pwd)/ptt_calc.log"
echo "退出：按 ctrl+alt+q，或 pkill -f 'python3 daemon.py'"
