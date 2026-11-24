#!/bin/bash
# 容器入口：写入本题 flag，生成主机密钥，前台跑 sshd。
set -e

: "${RANGE_OPS_FLAG:=SATCTF{0ps_console_bootstrap_2026}}"

# flag 只在 root 可读目录里，普通账号读不到 —— 必须真提权。
mkdir -p /root
printf '%s\n' "$RANGE_OPS_FLAG" > /root/ops_master.key
chown root:root /root/ops_master.key
chmod 600 /root/ops_master.key
chmod 700 /root

mkdir -p /run/sshd
ssh-keygen -A >/dev/null 2>&1

exec /usr/sbin/sshd -D -e -o PermitRootLogin=no -o PasswordAuthentication=yes
