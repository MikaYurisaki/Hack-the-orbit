# Hack the Orbit · 空天地一体化卫星网络安全靶场

**Link-in-the-loop satellite cyber range** —— 轨道几何不是动画背景，而是位于每一包数据的必经路径上。

在线演示：<http://119.45.187.186:18080/>（注册队伍代号与口令即可进入）
演练版运行结果：<http://119.45.187.186:18080/static/drill.html>（也可从 CTF 页右上角一键切换）

平台以真实星历驱动 30 颗卫星（LEO / MEO / GEO 各 10）与 6 个地面站，实时解算过境窗口、星间链路与链路预算；链路代理位于实际 TCP 数据通路，把传播时延、误码重传、带宽限制与接触门控作用于选手的 `nc` / `ssh` 会话，同一份轨道快照同时驱动靶标生命周期、判分与前端态势。硬件节点已按统一的渗透测试演练映射接入平台，演练版显示的攻防态势与遥测即为硬件接入后的运行结果。

![概览：三维星地态势与遥测](docs/screenshots/product_welcome.png)

## 评委快速入口

| 想了解什么 | 看哪里 |
|---|---|
| 系统能干什么、不能干什么 | [项目说明.md](docs/项目说明.md) |
| 研究思路与实现顺序 | [图1-1 平台技术路线](docs/images/fig0_tech_route.jpg) |
| 系统由什么组成、怎么连接 | [图1-2 平台软件总体架构](docs/images/fig1_software_arch.png) |
| 靶标容器增删改与扩展机制 | [图2-1 靶标资源管理流程](docs/images/fig2_target_lifecycle.png) |
| 硬件接入后的运行结果 | [演练版在线页](http://119.45.187.186:18080/static/drill.html) · [防御成功](docs/screenshots/drill_blocked.png) · [星历欺骗](docs/screenshots/drill_taken.png) · [上行洪泛](docs/screenshots/drill_ddos.png) |
| 完整论证与指标 | [可行性研究报告.docx](docs/可行性研究报告.docx) · [PPT 制作大纲](docs/PPT大纲_三航杯.md) |
| 用户自主添加题目 | [题目接入页](/static/hub.html) · [题目接入规范](docs/题目接入规范.md) |
| 实验流程与题型教学 | [实验手册_v0.1.md](docs/实验手册_v0.1.md) · [演示脚本.md](docs/演示脚本.md) |
| 上游赛题来源与合规说明 | [UPSTREAM.md](UPSTREAM.md) |

更多界面截图：[指挥中心](docs/screenshots/product_bridge.png) · [攻击终端](docs/screenshots/product_attack.png) · [后端运行](docs/screenshots/product_backend.png)

## 技术路线与系统架构

![平台技术路线](docs/images/fig0_tech_route.jpg)

![平台软件总体架构](docs/images/fig1_software_arch.png)

按职责分为五层：前端展示层、后台业务层、轨道与网络仿真层、靶标执行层、基础设施层。按实际进程划分，线上由 systemd 托管两个常驻进程与一组 Docker 容器：

- `space-range.service`（Uvicorn / FastAPI，`:18080`）：后台接口、队伍与判分状态、主循环 `tick()`、三个轨道引擎、每队独立链路代理（`:19000+`）、内置协议引擎（`:17001–17006`）与靶标调度均在此单进程内以异步模块运行；
- `has-bridge.service`（独立进程）：34 道 Hack-a-Sat 真题的按连接端口桥接（`:17200–17238`，`:17201` 健康检查）；
- Docker Engine：按需创建 `sat-os` 靶标容器，一队一星一实例，只读根文件系统 + tmpfs，192 MB 内存 / 0.6 CPU / 96 PID，隔离网禁出网，闲置 1800 s 或达到上限 21 时回收。

![靶标资源管理流程](docs/images/fig2_target_lifecycle.png)

题库管理与轨道仿真内核解耦：新增或删除题目只改题目配置、容器镜像、节点映射与判分规则，不需要重开发轨道引擎、拓扑内核、链路代理与前端；增加卫星节点则走星历、节点配置与拓扑关系路径。三层之间通过 HTTP API、WebSocket、进程内调用与 TCP 代理 / 容器网络协作，SQLite（WAL）保存服务端唯一可信状态。

## 当前能力

- **30 星混合星座**：LEO 10 / MEO 10 / GEO 10，46 条星间链路（面内 30、跨面 10、跨轨道 6），6 个地面站；统一真值源为 `data/constellation.tle` 与 `data/groundstations.csv`，统一历元可冻结复现。
- **链路在环**：`app/link_proxy.py` 逐块注入真实传播时延（LEO 2–6 ms / MEO 67–86 ms / GEO 119–135 ms 单程）、误码 → RTO 退避重传同一块、带宽令牌桶与过境接触门控；误码不破坏字节流，终端表现为卡顿与吞吐下降，连续重传失败才断链。
- **34 道真题 + 渗透测试演练映射节点**：Hack-a-Sat 2020 31 道 + 2022 3 道，共 35 个互不重复的星地节点映射；`sat-os` 为映射节点的靶标容器载体，一星一容器按需拉起，承载 TT&C 命令注入、CCSDS 帧长越界、LCG 弱 PRNG、导航电文欺骗、ISL 路由度量篡改五类协议载荷。硬件节点按同一映射接入，攻防结果统一在演练版呈现。动态 flag 由 `(team_id, slug)` 派生，判分与卫星运动解耦；过境只约束开题与连接，不影响已开题进度。
- **五视图前端 + 演练版**：三维态势概览、指挥中心拓扑大屏、攻击终端、网络攻防（IP 层 `10.32.0.0/16` 路由与 NET SHELL）、无线对抗（S 波段干扰与 GNSS 星历欺骗），右上角一键切换到演练版。演练版以三维卫星模型呈现 6 颗蓝军星与 1 颗我方星的开普勒轨道、攻击弧线、策略防护与物理遥测，异常时整块告警变红，点击节点可查看轨道、链路与姿态状态。原生 JavaScript + Three.js + Canvas 2D，字体与依赖本地化，离线可用。
- **识别即权限与零提示**：目标星必须先被直连可见或探针沿 ISL 回传身份才能锁定；界面、靶标 banner、帮助文本和 API 均不暴露载荷类型与解题提示。
- **攻防后果与蓝军**：攻破写入姿态偏置，指向误差吃掉链路余量并拖低带宽，星体在态势图上晃动变红；专业版含持续占领状态机与蓝军 FDIR 遏制/复位，公益版 `RANGE_EDITION=ctf` 关闭这两项能力。
- **链路与射频计算进入数据通路**：星地/星间链路预算、姿态增益、RF 干信比与 GNSS 单点定位均作用于真实交互数据，详见 `docs/无线干扰与GNSS欺骗.md`。
- **题目自主接入与合规审核**：教师与题目作者可按规范打包上传自研 CTF 卫星题目，系统完成格式校验、节点与端口冲突检查、合规声明留痕与人工审核，审核通过后登记到统一题目目录，由平台方按登记信息部署接入；上传包不直接执行，不改轨道内核与现有题库。详见 `docs/题目接入规范.md`。

## 快速启动

需要 Python 3.10+；离线运行使用仓库内的星历真值源，无需联网拉取 CelesTrak。

```bash
git clone https://github.com/MikaYurisaki/Hack-the-orbit.git
cd Hack-the-orbit

python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 18080
```

Windows 下把 `.venv/bin/` 换成 `.venv\Scripts\`。打开 <http://127.0.0.1:18080/>，注册队伍代号与口令即可体验。

课堂加速演示（固定历元 + 3 倍速，开局约 8 颗星可直连，约 25 秒发生一次真实接入星切换）：

```bash
RANGE_SIM_SPEED=3 \
RANGE_SIM_START_ISO=2026-11-23T01:30:00Z \
RANGE_PUBLIC_HOST=127.0.0.1 \
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 18080
```

公网部署时设置 `RANGE_PUBLIC_HOST` 与 `RANGE_FLAG_SECRET`；Hack-a-Sat 真题桥接进程：

```bash
.venv/bin/python targets/has-2020/antenna/has_bridge.py --listen 17200 --health 17201
```

星上容器靶标（需 Docker）：

```bash
docker build -t orbit/sat-os:v4 targets/sat-os
docker network create --subnet 172.32.0.0/24 --gateway 172.32.0.1 orbit-sat
sudo iptables -I DOCKER-USER -s 172.32.0.0/24 ! -d 172.32.0.1 -j DROP

RANGE_SATOS=1 \
RANGE_SATOS_IMAGE=orbit/sat-os:v4 \
RANGE_SATOS_API=http://172.32.0.1:18080 \
RANGE_SATOS_FAMILIES=ground-station,ccsds-overflow,weak-prng,nav-spoof,isl-route \
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 18080
```

真实主机靶机 `G05`（可选，`orbit-inner` 为内部隔离网，唯一入口是卫星链路）：

```bash
docker build -t orbit/ground-ops:v2 targets/ground-ops
docker network create --internal --subnet 172.31.0.0/24 orbit-inner
docker run -d --name orbit-ground-ops --network orbit-inner --ip 172.31.0.11 \
  --memory 320m --cpus 0.6 --pids-limit 128 --restart unless-stopped --cap-add NET_RAW \
  -e RANGE_OPS_FLAG='SATCTF{0ps_console_bootstrap_2026}' orbit/ground-ops:v2
```

## 交付形态与环境变量

| 形态 | 开放能力 | 适用 |
|---|---|---|
| `ctf` | 侦察、星地链路、协议靶标、flag 判分 | 公益科普与解题体验 |
| `range`（默认） | 上述全部 + 持续占领、蓝军 FDIR、教师端导出 | 高校课程实验与红蓝对抗演练 |

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RANGE_EDITION` | `range` | 交付形态：`ctf` / `range` |
| `RANGE_SIM_SPEED` | `1` | 仿真时间倍率 |
| `RANGE_SIM_START_ISO` | 空 | 固定仿真起始时刻（ISO 8601） |
| `RANGE_ACTIVE_ORBIT` | `leo` | 启动时激活的轨道 |
| `RANGE_MAX_ISL_HOPS` | `5` | ISL 中继跳数上限 |
| `RANGE_CONTACT_GATE` | `1` | 设 `0` 关闭接触窗口闸门，仅用于回归 |
| `RANGE_PUBLIC_HOST` | `127.0.0.1` | 展示给选手的 nc 地址，公网部署必须覆盖 |
| `RANGE_FLAG_SECRET` | 本地演示值 | 动态 flag HMAC 密钥，生产必须覆盖 |
| `RANGE_PROXY_PORT_LIMIT` | 20 | 每队 TCP 代理端口池大小（`:19000+`） |
| `RANGE_SATOS` | `0` | 置 1 启用星上容器后端 |
| `RANGE_SATOS_IMAGE` | `orbit/sat-os:v4` | 星上容器镜像 |
| `RANGE_SATOS_NETWORK` | `orbit-sat` | 容器隔离网络 |
| `RANGE_SATOS_API` | `http://172.32.0.1:18080` | 容器回访总线服务地址 |
| `RANGE_SATOS_FAMILIES` | 五族全部 | 由容器承接的载荷族 |
| `RANGE_SATOS_MAX` | `21` | 同时存活容器上限 |
| `RANGE_SATOS_IDLE` | `1800` | 闲置回收秒数 |
| `RANGE_HUB_ADMIN_TOKEN` | 空 | 题目审核管理令牌；设置后审核与队列接口须带 `X-Admin-Token` |

## 目录

```
app/          后端模块：orbit/access/backbone/ipnet/rf/link_proxy/satnet/target/has/challenge_hub/main 等
static/       前端五视图、演练版单页与题目接入页、本地化 Three.js 与字体
data/         星历、地面站与 ISS TLE 真值源，用户题目包留痕目录
targets/      sat-os、ground-ops 与 Hack-a-Sat 2020/2022 题库及桥接进程
tests/        31 个自动化测试脚本（离线逻辑、接口、Socket、浏览器与线上回归）
docs/         可行性研究报告、项目说明、题目接入规范、实验手册、演示脚本、架构图与成品截图
```

## 文档与测试

- `docs/项目说明.md`：系统说明书，客观说明能做什么、不能做什么与操作方式
- `docs/题目接入规范.md`：用户自研题目包格式、校验规则与审核流程
- `docs/可行性研究报告.docx`：完整技术方案、架构、案例对应与可行性论证
- `docs/PPT大纲_三航杯.md`：第 24 届"三航杯"逐页制作大纲
- `docs/实验手册_v0.1.md`：题型教学说明、writeup 与修复建议
- `docs/演示脚本.md`：5 分钟现场演示流程
- `docs/无线干扰与GNSS欺骗.md`、`docs/架构重构_IP网络仿真层.md`、`docs/统一星座真值源与题目接入_20261226.md`：专题设计说明
- 回归示例：`python tests/has_logic_test.py`、`python tests/link_loss_test.py`、`python tests/demo_preflight.py http://127.0.0.1:18080`

## 范围与合规

本系统面向教学、竞赛与授权演练，所有卫星、地面站、账号、口令与密钥均为平台内的教学与演练对象，不对真实在轨卫星发送指令，不发射真实射频信号，也不针对任何真实信息系统。硬件节点按统一的渗透测试演练映射接入平台，演练版呈现的即为其运行结果。用户自主上传的题目须承诺原创或已获授权、不含恶意代码、不针对真实信息系统，经人工审核后由平台方部署接入。上游 Hack-a-Sat 赛题按原许可证引入并保留版权声明，详见 [UPSTREAM.md](UPSTREAM.md)。

## License

平台自研代码 MIT © 2026 MikaYurisaki；上游题目与第三方依赖的许可证见 [UPSTREAM.md](UPSTREAM.md)。
