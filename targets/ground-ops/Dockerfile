# 地面段运维网关靶机
#
# 这是一台"真机"，不是协议模拟器：选手从卫星链路 ssh 进来，做信息收集、
# 发现 SUID 运维工具的语法注入、拿 root、读 /root/ops_master.key。
# 只有在内部 bridge 上才有这个容器，公网无法直连，唯一入口是链路代理。

FROM debian:bookworm-slim AS build

# 国内服务器直连 deb.debian.org 会超时，构建期换镜像源；可用 --build-arg 覆盖。
ARG APT_MIRROR=mirrors.aliyun.com
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources

RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*

COPY satctl.c /tmp/satctl.c
RUN gcc -O2 -s -o /usr/local/bin/satctl /tmp/satctl.c

FROM debian:bookworm-slim

ARG APT_MIRROR=mirrors.aliyun.com
ENV DEBIAN_FRONTEND=noninteractive
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      openssh-server iputils-ping procps less sudo ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# 运维账号。弱口令就是这道题的入口，题面提示"站点呼号加年份"。
RUN useradd -m -s /bin/bash gs-ops \
 && echo 'gs-ops:Relay05-2026' | chpasswd

COPY --from=build /usr/local/bin/satctl /usr/local/bin/satctl
RUN chown root:root /usr/local/bin/satctl && chmod 0755 /usr/local/bin/satctl

# 值班人员需要免密跑巡检工具 —— 真实世界里最典型的本地提权配置错误。
RUN printf '%s\n' \
      '# ground-segment patrol jobs' \
      'gs-ops ALL=(root) NOPASSWD: /usr/local/bin/satctl' \
      > /etc/sudoers.d/patrol \
 && chmod 0440 /etc/sudoers.d/patrol

# 现场环境：站点配置、运维日志、账号备忘
RUN mkdir -p /etc/satctl /var/log
COPY station.conf /etc/satctl/station.conf
COPY station.env /home/gs-ops/station.env
COPY mission.txt /home/gs-ops/mission.txt
RUN printf '%s\n' \
      '2026-11-22T14:02Z AOS  RELAY-05  el=37.4  link=up' \
      '2026-11-22T14:11Z LOS  RELAY-05  checkpoint cleared' \
      '2026-11-23T02:40Z NOTE root ran satctl via patrol cron' \
      > /var/log/satctl.log \
 && chown -R gs-ops:gs-ops /home/gs-ops \
 && chmod 640 /home/gs-ops/station.env

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 22
ENTRYPOINT ["/entrypoint.sh"]
