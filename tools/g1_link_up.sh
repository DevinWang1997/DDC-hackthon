#!/bin/sh
# 给 S100 接宇树 G1 开发者网口的网卡配地址（默认 eth0）。
# G1 的内部地址是 192.168.123.161；PC 侧用 192.168.123.100/24。
#
# 用法（在 S100 上，root）：
#   sh g1_link_up.sh          # 默认 eth0
#   sh g1_link_up.sh eth1     # 指定网卡
set -e

IFACE="${1:-eth0}"

if [ ! -e "/sys/class/net/$IFACE" ]; then
    echo "错误：没有网卡 $IFACE" >&2
    exit 1
fi

ip link set "$IFACE" up
ip addr replace 192.168.123.100/24 dev "$IFACE"

echo "== $IFACE =="
ip -4 -br addr show dev "$IFACE"
echo "== 链路状态 =="
cat "/sys/class/net/$IFACE/operstate"
echo "== ping G1 (192.168.123.161) =="
ping -c 3 -W 1 192.168.123.161 || {
    echo "ping 不通。检查：G1 是否开机、网线是否插在 G1 的 LAN 口和 $IFACE 上。" >&2
    exit 2
}
