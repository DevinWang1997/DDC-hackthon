#!/bin/sh
# 等 G1 的网线插到 S100 的 eth0，自动配好地址、检查状态，然后让 G1 挥手。
#
# 用法（在 S100 上）：
#   sh g1_greet_when_connected.sh [网卡] [最多等多少秒]
# 默认 eth1、900 秒（本机 G1 接在 eth1）。
#
# 注意：只有 G1 处于站立/运动状态（FSM 4/500 等）时才会挥手；
# 如果 G1 在阻尼/坐下/零力矩状态，脚本会拒绝发送，不会让机器人动。
set -u

IFACE="${1:-eth1}"
WAIT="${2:-900}"

echo "等待 $IFACE 插上网线（最多 ${WAIT} 秒）..."
elapsed=0
while [ "$(cat "/sys/class/net/$IFACE/operstate" 2>/dev/null)" != "up" ]; do
    sleep 2
    elapsed=$((elapsed + 2))
    if [ "$elapsed" -ge "$WAIT" ]; then
        echo "超时：$IFACE 仍然没有链路（网线没插或 G1 没开机）"
        exit 1
    fi
done

echo "检测到链路，给 $IFACE 配 192.168.123.100/24 ..."
ip link set "$IFACE" up
ip addr replace 192.168.123.100/24 dev "$IFACE"

echo "等待 G1（192.168.123.161）响应 ..."
ok=0
i=0
while [ "$i" -lt 15 ]; do
    if ping -c 1 -W 1 192.168.123.161 >/dev/null 2>&1; then
        ok=1
        break
    fi
    i=$((i + 1))
    sleep 1
done
if [ "$ok" -ne 1 ]; then
    echo "链路有了，但 ping 不通 192.168.123.161。检查网线是否插在 G1 背部的 LAN 口，以及 G1 是否开机。"
    exit 2
fi

cd /opt/swarmx/g1-sdk || exit 3

echo "==== 读取状态 ===="
PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py check --interface "$IFACE"

echo "==== 挥手 ===="
PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py greet --interface "$IFACE" --execute
