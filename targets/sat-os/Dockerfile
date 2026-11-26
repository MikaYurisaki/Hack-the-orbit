# 星上操作系统靶机（sat-os）
#
# 这不是协议模拟器：选手从地面站链路进来，落到的是 TT&C 网关，选业务码
# 之后 forkpty 起真实进程——ls / ps / cat / sudo 全部作用在这台容器的
# 真实文件系统上。载荷层的命令注入也是真的 system()，不是字符串拼接。
#
# 只挂在内部 bridge 上，公网无法直连；唯一入口是平台链路代理（19000+队伍）。
FROM debian:bookworm-slim AS build

ARG APT_MIRROR=mirrors.aliyun.com
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources

RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY ttc.c tmtd.c satctl.c ./
RUN gcc -O2 -s -Wall -o /out-ttc ttc.c \
 && gcc -O2 -s -Wall -o /out-tmtd tmtd.c \
 && gcc -O2 -s -Wall -o /out-satctl satctl.c


FROM debian:bookworm-slim

ARG APT_MIRROR=mirrors.aliyun.com
ENV DEBIAN_FRONTEND=noninteractive
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources

# 一台卫星该有的东西：进程工具、日志、编辑器、受限 shell、sudo。
# 不装 sshd —— 星上对外的是 TT&C 业务网关，不是运维登录口。
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      procps less curl sudo util-linux ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /usr/local/libexec /opt/payload/data /opt/payload/sealed \
             /var/satbus/creds /var/satbus/log /etc/sat-os

COPY --from=build /out-ttc /usr/local/bin/ttc
COPY --from=build /out-tmtd /usr/local/bin/tmtd
COPY --from=build /out-satctl /usr/local/bin/satctl
COPY tmdiag /usr/local/libexec/tmdiag
COPY busdiag /usr/local/libexec/busdiag

RUN chmod 0755 /usr/local/bin/ttc /usr/local/bin/tmtd /usr/local/bin/satctl \
              /usr/local/libexec/tmdiag /usr/local/libexec/busdiag \
 && chown root:root /usr/local/bin/satctl /usr/local/libexec/busdiag

# 载荷账号：地面能看到的一切都在这台机器上，但它读不到总线凭据与封存载荷。
RUN useradd -u 1000 -m -d /opt/payload -s /bin/bash payload \
 && chown -R payload:payload /opt/payload

# 厂商交付时留下的免密条目：诊断脚本需要 root 才能读总线日志。
# 这是真实世界里最常见的一类配置，也是这道题的提权点。
RUN printf '%s\n' \
      '# payload vendor diagnostics (installed 2026-04-11)' \
      'payload ALL=(root) NOPASSWD: /usr/local/bin/satctl diag *, /usr/local/bin/satctl comms *, /usr/local/bin/satctl adcs *, /usr/local/bin/satctl status' \
      > /etc/sudoers.d/payload-diag \
 && chmod 0440 /etc/sudoers.d/payload-diag

# 星上值守记录：谁在什么时候动过总线。
RUN printf '%s\n' \
      '2026-11-22T03:12Z bus: payload channel opened by GS-XIAN' \
      '2026-11-22T03:41Z bus: comms key rotated (ops)' \
      '2026-11-22T07:05Z adcs: hold mode nominal, kp=2.4' \
      '2026-11-23T01:30Z bus: AOS window, TM lock ok' \
      > /var/satbus/log/bus.log \
 && chmod 0644 /var/satbus/log/bus.log

COPY entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh

EXPOSE 2323
ENTRYPOINT ["/entrypoint.sh"]
