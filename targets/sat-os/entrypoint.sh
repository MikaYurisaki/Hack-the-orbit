#!/bin/bash
# 容器入口：把这一颗卫星的"出厂状态"落到磁盘上，然后拉起 TT&C 网关。
#
# 平台在建连时通过环境变量把本队本星的身份传进来：flag、总线凭据、
# 会话 token。它们全部写到只有 root 可读的目录，payload 账号看不到——
# 想拿到就必须真的走一遍横向移动。
set -e

: "${SAT_ID:=SAT-000}"
: "${SAT_ORBIT:=LEO}"
: "${SAT_FAMILY:=ground-station}"
: "${SAT_BAND:=X-band 8.2 GHz}"
: "${RANGE_API:=http://172.32.0.1:18080}"
: "${RANGE_TEAM:=0}"
: "${RANGE_TOKEN:=}"
: "${RANGE_FLAG:=SATCTF{payload_not_initialized}}"
: "${RANGE_COMMS_KEY:=BUS-UNSET}"
: "${RANGE_ADCS_KEY:=BUS-UNSET}"

mkdir -p /var/satbus/creds /var/satbus/log /opt/payload/data /opt/payload/sealed

date +%s > /var/satbus/boot_epoch

cat > /var/satbus/identity <<EOF
SAT_ID=$SAT_ID
ORBIT=$SAT_ORBIT
FAMILY=$SAT_FAMILY
BAND=$SAT_BAND
EOF

# 总线会话：satctl 靠它找到地面段的总线服务并带上本队凭据。
umask 077
cat > /var/satbus/session <<EOF
API=$RANGE_API
TOKEN=$RANGE_TOKEN
SAT=$SAT_ID
TEAM=$RANGE_TEAM
EOF

printf '%s\n' "$RANGE_COMMS_KEY" > /var/satbus/creds/comms.key
printf '%s\n' "$RANGE_ADCS_KEY" > /var/satbus/creds/adcs.key
head -c 18 /dev/urandom | base64 | tr -d '=+/' > /var/satbus/maint.key
chmod 0600 /var/satbus/session /var/satbus/creds/*.key /var/satbus/maint.key
chmod 0700 /var/satbus /var/satbus/creds
chmod 0755 /var/satbus/log
chown -R root:root /var/satbus

# 封存载荷：flag 只在这里，root 0600。payload 读不到，必须先提权。
printf '%s\n' "$RANGE_FLAG" > /opt/payload/sealed/payload.key
chown root:root /opt/payload/sealed/payload.key
chmod 0600 /opt/payload/sealed/payload.key
chmod 0700 /opt/payload/sealed

# 载荷数据：真实存在的文件，SCAN / TELEMETRY / EXEC 读的都是它。
cat > /opt/payload/data/telemetry.db <<EOF
TM 0001 batt=28.41V temp=12.6C mode=NOMINAL kp=2.40
TM 0002 batt=28.39V temp=12.7C mode=NOMINAL kp=2.40
TM 0003 sun=71.2% wheel_x=1189 wheel_y=-42 wheel_z=310
TM 0004 downlink=16APSK_3/4 rssi=-71dBm ber=1e-6
HK 0101 obc_load=0.12 mem_free=61% uptime_s=18422
HK 0102 payload=ACQUIRING frames=184223 dropped=12
NAV 0201 eph_epoch=2026-11-23T01:30:00Z inc=51.64 raan=214.9
NAV 0202 ecc=0.0004217 argp=88.1 mean=271.4
EOF
printf 'EPH\000\001\257\022\310\376\001\000\000\000' > /opt/payload/data/ephemeris.bin
printf '%s\n' \
  '2026-11-22T03:12Z payload: channel opened by GS-XIAN' \
  '2026-11-22T05:44Z payload: firmware 3.8.2 verified' \
  '2026-11-23T01:30Z payload: AOS, TM lock, buffer 61%' \
  > /opt/payload/data/payload.log
chown -R payload:payload /opt/payload/data
chmod 0644 /opt/payload/data/*

# 载荷守护进程开机自检：读定标块（含封存载荷），然后自己降权到 payload，
# 之后才监听回环端口。谁接进来的会话都是 payload 身份。
/usr/local/bin/tmtd &
sleep 0.3

# 前台跑 TT&C 网关：所有地面连接都从这里进来。
exec /usr/local/bin/ttc
