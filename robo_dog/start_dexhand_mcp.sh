#!/bin/bash
# 启动"让灵巧手替机器狗出拳"的工具服务。由开机入口 /userdata/vbot/init.sh 调用，也可以手动运行：
#     bash /userdata/vbot/ddc/start_dexhand_mcp.sh
# 停止：pkill -u vbot -f '/userdata/vbot/ddc/dexhand_mcp[.]py'
umask 077
APP=/userdata/vbot/ddc

mkdir -p "$APP/logs" "$APP/run"
cd "$APP" || exit 1
# 日志超过 1 MB 时清空，避免写满存储
if [ -f "$APP/logs/startup.log" ] && [ "$(stat -c %s "$APP/logs/startup.log")" -gt 1000000 ]; then
    : > "$APP/logs/startup.log"
fi

# 文件锁：已有实例在运行时不再启动第二个
exec 9>"$APP/run/dexhand_mcp.lock" || exit 1
if ! flock -n 9; then
    printf '%s\n' '工具服务已经在运行，不再启动第二个' >&2
    exit 1
fi
exec python3 -u "$APP/dexhand_mcp.py"
