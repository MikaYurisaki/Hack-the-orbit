# 地面段运维网关靶机（G05 / OPS）

真实主机靶机。平台不再用 Python 模拟协议，而是把选手的字节流直接透传到这台
Debian 容器的 sshd 上 —— 选手看到的、打的，都是真的 OpenSSH。

## 渗透链

1. **落地**：`gs-ops / Relay05-2026`（弱口令，题面提示"站点呼号加年份"）
2. **信息收集**：`~/station.env` 里写着巡检工具要用 sudo 跑
3. **提权**：`sudo -l` 显示 `gs-ops` 可免密执行 `/usr/local/bin/satctl`，
   而 satctl 用 `snprintf` 把参数直接拼进 `/bin/sh -c` 的命令串
   → `sudo satctl ping "127.0.0.1; /bin/bash"` 拿到 root
4. **取旗**：`/root/ops_master.key`（root:root 0600）

## 构建与运行

```bash
docker build -t orbit/ground-ops:v2 .

# 靶机只在内部 bridge 上，容器不可出网，公网也无法直连；
# 唯一入口是平台的链路代理（19000 + team_id）。
docker network create --internal --subnet 172.31.0.0/24 orbit-inner
docker run -d --name orbit-ground-ops --network orbit-inner --ip 172.31.0.11 \
  --memory 320m --memory-swap 320m --cpus 0.6 --pids-limit 128 \
  --restart unless-stopped --cap-add NET_RAW \
  -e RANGE_OPS_FLAG='SATCTF{0ps_console_bootstrap_2026}' \
  orbit/ground-ops:v2
```

`RANGE_OPS_FLAG` 必须与平台侧的 `RANGE_OPS_FLAG` 一致，否则提交判不了分。

## 验证

```bash
# 容器在听 22
python3 -c "import socket;s=socket.create_connection(('172.31.0.11',22),3);print(s.recv(64))"

# 经卫星链路（先建队并把 active_challenge 切到 G05，端口为 19000+team_id）
sshpass -p 'Relay05-2026' ssh -o StrictHostKeyChecking=no -p 19001 gs-ops@<平台地址>
```

平台侧一键回归：

```bash
RANGE_BASE=http://127.0.0.1:18080 python3 tests/target_test.py
```

## 注意

- 这是**共享单实例**：所有队伍用同一个容器、同一个 flag。要按队隔离，得每队
  起一个容器并注入各自 flag，那是下一步（4C8G 目前最多同时跑 3~4 台）。
- 靶机内容带真实漏洞，**绝不能暴露到公网**。只用 `--internal` 网络，不要加
  `-p` 端口映射。
