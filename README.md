# Hack the Orbit · 空天地一体化卫星网络安全靶场

**Link-in-the-loop satellite cyber range.** 轨道几何不是动画背景，而是位于每一包数据的必经路径上。

一个**链路在环**的星地网络安全教学靶场原型：链路代理按实时解算的斜距、仰角、多普勒、AOS/LOS 和星间路由注入时延、丢包与真断链，同一份计算结果同时驱动靶标生命周期和 Web 态势。

在线演示：<http://119.45.187.186:18080/>

![欢迎页：卫星态势与遥测](docs/screenshots/welcome.png)

M3 在 M2 的 LEO 星座互联之上，完成了两件关键事：

1. **MEO/GEO 也是多星星座**，三轨道共 20 颗星（LEO 10 / MEO 5 / GEO 5），默认同屏显示为一个混合网络；
2. **每颗星对应一道独立靶场题**，共 20 个独立 flag、会话与判分记录。切题不是换一个标签，而是真的改变目标星、ISL 路由、靶标实例和 flag。

## 界面

三个视图，顶栏 Tab 或 URL hash（`#welcome` / `#bridge` / `#attack`）直达：

- **概览**：横向的 3D 星地拓扑框。地面站有两层视野：内层**直连圈**（LEO 约 1400 km）可建链，外层**雷达搜索圈**（约 2.6 倍，LEO 3600 km）只能看到回波，用来预告哪些星将要进入直连窗口（`AOS T-13m`）；雷达圈外不渲染。点击圈内卫星，相当于发一包探测帧，ISL 路径与沿途邻居回传身份后才会逐颗点亮。目标卡只显示常规星地链路能读到的平台遥测（编号、高度、倾角、母线电压、温度、仰角、斜距、时延、多普勒），不显示题目与分值；点【建立链路】进入指挥中心。
- **指挥中心**：飞船驾驶舱视角。中央大屏就是**真实的地球与整条星座**（与概览共用同一台渲染器，不是另画的示意图）：点击任意已知卫星，该星、经过它的星间通路以及通路上的所有卫星一起点亮，地球与其余卫星压暗，右侧「遥测面板」同步显示平台状态、轨道根数与链路。底部电子管数字显示在轨卫星、已占领与总分。
- **攻击终端**：**只有被识别出来的星才进得来**。目标下拉只列侦察表里的卫星；没有在星图上点过任何星时，攻击终端 Tab 会退回指挥中心并提示先去点选。顶部锁定条把 `目标 / 平台 / 接入星 / 路由 / 时延 / 链路` 串在一起——目标星在星间链路后面时，接入星单独列出、路由显示 `RELAY 3` 与完整四跳路径，不再用「目标星可见性」冒充链路状态。**链路不通时，上行终端不接受连接、星上遥测全部置空**，面板上只留一行说明（下次 AOS 倒计时 / 姿态异常原因），不会出现"明明 NO CONTACT 却给出一条能 nc 的地址"这种自相矛盾的状态。下面是身份、目标、星上总线、上行、提交五个面板，不含任何题解提示。选到真实主机题时接入命令自动从 `nc` 换成 `ssh`。

URL 支持 `?sat=M01-03` 直接锁定某颗星，方便上课时投屏到指定题目。

![概览：点击卫星弹出的目标卡](docs/screenshots/sat-card.png)

![指挥中心：拓扑大屏与电子管计数](docs/screenshots/bridge.png)

![攻击终端：目标锁定与提交面板](docs/screenshots/attack-console.png)

![真实主机题 G05：接入命令变成 ssh，OWLT 223ms](docs/screenshots/ops-target.png)

![星上三舱：载荷 → 通信 → 姿控打穿后，指向误差吃掉链路余量](docs/screenshots/attack-bus.png)

## 当前能力

- **三种轨道、20 颗星同屏**：LEO 10 星（真实 ISS TLE/SGP4 派生，2 面 × 5 星）；MEO 5 星（2 面 3+2，解析圆轨道）；GEO 5 星（4 颗不同经度中继星 + 1 颗地面段运维网关）。三者共用同一套 `metrics()` 与链路代理，并且在态势图上通过 LEO↔MEO、MEO↔GEO 激光中继连成一个混合网络。右上角「GROUND LINK」面板实时显示当前可直连星数及各轨道分布。
- **星间激光链路（ISL）**：面内环形链路 + 相邻面同相位跨面链路；按各轨道真实几何和距离上限动态判定可用性，Dijkstra 求最小时延路径。
- **一星一题映射**：每颗星有唯一 challenge slug（`L01-01`、`M01-03`、`G04` 等）、独立动态 flag、独立判分。选题后自动切到该星所在轨道，并高亮「地面站 → 接入星 → ISL 中继 → 目标星」的完整路径。
- **五类载荷题型**：
  1. 地面站命令注入与明文遥测（GS-CMD）
  2. CCSDS 帧长度有符号解析溢出（CCSDS）
  3. 星载认证弱 PRNG 令牌预测（AUTH）
  4. 导航电文弱校验与序列预测（NAV）
  5. 星间路由度量符号注入（ISL）
- **真实主机靶机（G05 / OPS）**：GEO 中继星下挂的不是模拟器，而是一台跑着 sshd 的 Debian 容器。链路代理对这类后端做**裸字节透传**——不写 hello、不写握手行，客户端看到的就是原生 OpenSSH；时延与丢包照旧按轨道几何注入，所以打字有明显往返延迟。容器只在 `--internal` 网络里、不做端口映射，公网无法直连，**唯一入口是卫星链路**。渗透链是真实的三步：弱口令登录 → `sudo -l` 发现免密运维工具 → 参数拼接拿到 root → 读 `/root/ops_master.key`。
- **星上操作系统靶机（sat-os）**：**20 颗星全部不再是协议模拟器**，而是一台真实的 Debian 容器（同一个镜像，按 `SAT_FAMILY` 拉起不同的星上进程）——`ground-station` 是厂商的 TM/DIAG 控制台，`ccsds-overflow` 是 `tcparse` 帧处理器，`weak-prng` 是 `auth-gw` 认证网关，`nav-spoof` 是导航上行，`isl-route` 是路由控制台。链路代理把字节流透传到容器里的 **TT&C 业务网关**（不是 shell 提示符），选手选业务码之后才进载荷或诊断通道；进去以后的 `ls`、`ps`、`sudo -l`、`/proc` 全部作用在容器的真实文件系统上。`ground-station` 星的载荷通道里 `EXEC` 是真 `system()`；封存载荷在 `/opt/payload/sealed`（root 0600），总线凭据在 `/var/satbus/creds`（root 0700 目录）——**必须先提权**。提权点来自厂商留下的 `sudo` 免密条目：`satctl diag` 的参数直接拼进 shell。`satctl` 再把命令发回平台的 `/internal/bus`，所以三舱状态、姿态动力学、计分仍然只有服务端一个真相源。容器 `--read-only` + tmpfs、只能访问宿主机总线接口、不能出网，一队一星一台、闲置回收。

  `nav-spoof` / `isl-route` 分别是导航上行与路由控制台：前者按固定步进推帧、校验只有 8 位 XOR，伪造下一帧即可注入；后者把 8 位路由度量当有符号数用，给一条负度量就会读穿到封存区。

  `weak-prng` 那一族连进去是 `auth-gw` 认证网关：同一会话连发两个令牌，32 位 LCG 只暴露高 16 位，低位穷举出来就能预测第三个；认证通过网关才把封存的载荷库口令交出来。这是设计缺陷，不靠内存破坏。

  CCSDS 那一族连进去是 `tcparse` 帧处理器而不是调试控制台：正常帧被接受，负长度帧按解析器的老代码（16 位长度当 `short` 用）从收帧窗口越界回显，抄进相邻的定标块——而定标块就是开机自检时读进来的封存载荷。这段内存只在那个进程里，没有 shell 可借。
- **接触窗口与信息不对称**：地面站覆盖半径由轨道高度与最低仰角几何解出（LEO 10° 约 1400 km / MEO 5° 约 7900 km / GEO 5° 约 8500 km），3D 地球上直接画出覆盖圈；圈外目标星只能经 ISL 中继，超过 `RANGE_MAX_ISL_HOPS`（默认 5）跳即不可达。服务端为每队维护独立侦察表：选题不会自动暴露目标星，只有过顶可见或探针沿 ISL 回传过的星才会出现在星图上；`POST /api/probe` 模拟向已知卫星发包并接收沿途节点身份。HUD 显示「CONTACT / NO CONTACT · 下次 AOS / NO ROUTE · 下次可达」；连接被拒时明确回 AOS 时间或下次可达窗口。
- **星上三舱模型（载荷 / 通信 / 姿控）**：每颗星不是一个"装题目的容器"，而是三个分系统。载荷舱是入口（现有五类漏洞引擎与真机）；载荷被打穿后会泄漏**星上总线凭据**，`BUS LOGIN comms <凭据>` 才能进通信舱（邻居表、链路密钥、转发度量）；通信舱的 `DIAG` 会漏出**姿控口令**，`BUS LOGIN adcs <口令>` 才能进姿控舱（控制增益、姿态偏置、反作用轮、安全模式）。三段是强制的横向移动链，不能跳步。
- **姿态耦合链路（物理真的影响成败）**：姿控舱写入超出稳定域的控制常数（如 `BUS ADCS PARAM kp 1e6`）后，姿态回路发散，指向误差按时间增长：天线主瓣增益按 `exp(-2.77(θ/θ3dB)²)` 下降，先吃掉标称链路余量，吃穿后按 dB 折算成额外丢包，同时可用带宽按增益成比例下降。表现出来就是 SSH 越来越卡、数据开始丢，最后 `LINK DOWN`：**攻击者会亲手打断自己的链路**。参数写入 `adcs` 舱即进入数据通路，不是界面上的装饰数字。
- **三舱计分与续活**：打穿载荷舱得该题 flag（100 分），横向登录通信舱 +15、姿控舱 +25 只算进度分；**三舱同时在线时再一次性结算 +60 协同分**（总额不变，但不打通全链拿不到大头）。上游掉线时下游会话/指令当场失效；蓝军遏制先摘载荷桥造成 P→C→A 级联失效，看门狗复位才轮换凭据。所有 `STATUS`/`PARAM` 回显与前端面板都带 `UPLINK OK/DEGRADED · 余量 · 带宽 · 丢包` 和 P→C→A 续活链。教师端 CSV 增加 `comms_owned` / `adcs_owned` / `bus_bonus` 三列。后台 `POST /api/bus/reset` 可做地面干预复位姿态（演示重来用）。
- **按会话链路仿真**：每支队伍一条 asyncio TCP 代理；每包数据按星地斜距 + ISL 各跳传播与处理时延注入时延，丢包按跳数累乘；窗口外连接直接断开，且已建立的会话保存检查点。
- **过境切换与状态检查点**：按仰角选出当前接入星（带滞回与最短驻留）。切换时旧 TCP 连接断开，重新计算 ISL 路由，并保存会话检查点；重连后靶标恢复同一道题的会话状态。
- **识别即权限**：目标星必须先被识别（直连可见，或探针沿 ISL 回传过身份）才能锁定。前端目标下拉按侦察表过滤，服务端在 `POST /api/challenge` 再校验一次，直接调接口也换不了没侦察过的星；进度表同样只包含已识别的卫星。
- **零提示**：界面、靶标 banner、帮助文本、总线菜单里没有任何漏洞类型、题解或"下一步该干什么"。载荷类型在 API 层被剥离，`/api/challenges` 只回编号与轨道位置；星上控制台只给运维命令与版本号，缺陷要靠自己发帧、发命令试出来。
- **服务端权威判分**：按 `(队伍, 卫星题目)` 独立生成 HMAC 动态 flag；数据库只存哈希；提示扣分、按题重置、事件审计全部在服务端。
- **Web 态势**：Three.js 3D 地球（真实纹理、夜光、云层、大气辉光、星空），可拖拽旋转/滚轮缩放；攻击终端有「星上三舱」面板（载荷→通信→姿控三节点、姿态/指向误差/链路余量/反作用轮遥测），姿态失控的卫星在星图上变红；地面站带呼吸光晕与上行光柱，三轨道覆盖圈按青/紫/琥珀分层；卫星按载荷着色，可直连星带脉冲光环，探针回传的 ISL 用亮青色弧线点亮；一星一题面板、跳数/ISL 时延/端到端单程时延、切换倒计时。为让三层轨道同屏可辨，前端只对**显示半径**做对数压缩，真实 ECEF 仍用于仰角、时延与路由计算。纹理与依赖全部本地化，离线可用。
- **教师端**：队伍进度汇总、AOS/LOS/切换事件审计、成绩 CSV 导出（UTF-8 BOM，Excel 可直接打开）。

## 快速启动

需要 Python 3.10+。首次运行会尝试拉取 CelesTrak TLE；拉不到时自动回退到仓库内的 `data/iss.tle` 缓存，离线也能跑。

```bash
git clone git@github.com:MikaYurisaki/Hack-the-orbit.git
cd Hack-the-orbit

python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 18080
```

Windows 下把 `.venv/bin/` 换成 `.venv\Scripts\`。打开 <http://127.0.0.1:18080/>。

> 靶场默认只生成到本地可用的 `nc 127.0.0.1 <端口>` 连接命令。部署到公网时设置 `RANGE_PUBLIC_HOST` 为服务器地址，否则选手拿到的命令不可用。

### 真实主机靶机（可选）

不部署靶机也能跑全部 20 道题，只是 `G05` 连上去会提示 `[TARGET OFFLINE]`。
要让 G05 变成真机：

```bash
docker build -t orbit/ground-ops:v2 targets/ground-ops
docker network create --internal --subnet 172.31.0.0/24 orbit-inner
docker run -d --name orbit-ground-ops --network orbit-inner --ip 172.31.0.11 \
  --memory 320m --cpus 0.6 --pids-limit 128 --restart unless-stopped --cap-add NET_RAW \
  -e RANGE_OPS_FLAG='SATCTF{0ps_console_bootstrap_2026}' \
  orbit/ground-ops:v2
```

平台 `RANGE_OPS_FLAG` 要与容器里的值一致（默认已对齐）。细节与渗透链见
[`targets/ground-ops/README.md`](targets/ground-ops/README.md)。

### 星上操作系统靶机（可选）

不部署也能跑全部 20 道题，只是 `ground-station` 族会回落到协议引擎。
要让这四颗星变成真机：

```bash
docker build -t orbit/sat-os:v4 targets/sat-os
docker network create --subnet 172.32.0.0/24 --gateway 172.32.0.1 orbit-sat
sudo iptables -I DOCKER-USER -s 172.32.0.0/24 ! -d 172.32.0.1 -j DROP
```

然后在服务里打开：

```bash
RANGE_SATOS=1 \
RANGE_SATOS_API=http://172.32.0.1:18080 \
RANGE_SATOS_FAMILIES=ground-station,ccsds-overflow,weak-prng,nav-spoof,isl-route \
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 18080
```

容器不是预先起好的：选手第一次建立链路时才创建，闲置半小时回收，
一队一星一台。攻击链、sudoers 配置与资源估算见
[`targets/sat-os/README.md`](targets/sat-os/README.md)。

### 课堂加速演示

```bash
RANGE_SIM_SPEED=3 \
RANGE_SIM_START_ISO=2026-11-23T01:30:00Z \
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 18080
```

这组参数下 LEO / MEO / GEO 三层各有卫星在地面站视野内（开局约 8 颗可直连），约 25 秒后发生一次真实的接入星切换；切换前后目标载荷星与 ISL 路由会同步重算。`RANGE_SIM_START_ISO` 固定仿真起点，便于复现；`RANGE_SIM_SPEED` 把真实 1 秒映射为 3 秒仿真时间。重启服务即可重置演示窗口。

## 网络攻防视图（IP 层）

第四个视图「网络攻防」把星地/星间/地面段统一编成 `10.32.0.0/16` 的 IP 网络：
路由表的直连/中继/不可达全部由真实轨道与姿态算出（过顶才通、过顶就断），
NET SHELL 可直接 `ping`/`nc` 验证；测控站 `10.32.1.53` 是物理隔离网硬边界，
任何探测返回 `ttc_hardened`，只开放 CCSDS 只读遥测。详见
`docs/架构重构_IP网络仿真层.md`。

## 无线对抗视图（RF / GNSS 发射层）

第五个视图「无线对抗」补齐卫星本体的信号面攻击：
- **干扰机链路预算**：按 EIRP 与自由空间损耗算干信比 J/S（S 波段上行打星 /
  GNSS L1 打接收机，门限 +3 dB）；被上行压制的星在 IP 层直接判 `JAMMED`，
  路由表与 `ping`/`nc` 同步断链，关闭后恢复；
- **GNSS 电文欺骗**：16 星导航星座 + 真实最小二乘单点定位；篡改广播星历的
  卫星位置（北/东/天偏移）与钟差后重发，接收机解算坐标整体漂移
  （如北 0.5 km / 东 −0.2 km → 误差 538.5 m），并可叠加 L1 干扰使其失锁。

详见 `docs/无线干扰与GNSS欺骗.md`。

## 交付形态

同一套内核、同一个数据库，用 `RANGE_EDITION` 切成两种产品形态：

| 形态 | 开放能力 | 适用 |
|---|---|---|
| `ctf` | 侦察、星地链路、五族协议靶标、三舱拆解、flag 判分 | 公开免费体验、科普与教学引流 |
| `range`（默认） | 上述全部能力 + 持续占领、蓝军 FDIR、教师端导出 | 学校授权的课程实验与红蓝对抗演练 |

切换只影响能力暴露和计分口径：CTF 形态不跑占领/蓝军定时判定，占领接口与教师端返回 `404 feature_disabled`，总分不含历史占领分。轨道、链路、容器、姿态等仿真内核两版完全一致。形态由 `/api/health` 与 `/api/state` 下发，前端据此切换顶栏徽标与面板。

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RANGE_EDITION` | `range` | 交付形态：`ctf` 公开版 / `range` 演练专业版 |
| `RANGE_SIM_SPEED` | `1` | 仿真时间倍率 |
| `RANGE_SIM_START_ISO` | 空 | 固定仿真起始时刻，ISO 8601 |
| `RANGE_ACTIVE_ORBIT` | `leo` | 启动时激活的轨道 |
| `RANGE_MAX_ISL_HOPS` | `5` | ISL 中继跳数预算；超过即目标星当前不可达 |
| `RANGE_CONTACT_GATE` | `1` | 设 `0` 关闭接触窗口闸门，仅用于旧版行为回归 |
| `RANGE_PUBLIC_HOST` | `127.0.0.1` | 页面展示给选手的 nc 地址，公网部署必须改为服务器地址 |
| `RANGE_FLAG_SECRET` | 本地演示值 | 动态 flag HMAC 密钥，生产必须覆盖 |
| `RANGE_SATOS` | `0` | 置 1 启用星上容器后端（sat-os） |
| `RANGE_SATOS_IMAGE` | `orbit/sat-os:v1` | 星上容器镜像（当前线上用 `orbit/sat-os:v4`） |
| `RANGE_SATOS_NETWORK` | `orbit-sat` | 容器所在网络 |
| `RANGE_SATOS_API` | `http://172.32.0.1:18080` | 容器回访总线服务的地址 |
| `RANGE_SATOS_FAMILIES` | 五族全部 | 由容器承接的载荷族，逗号分隔 |
| `RANGE_SATOS_MAX` | `21` | 同时存活的容器上限 |
| `RANGE_SATOS_IDLE` | `1800` | 闲置回收秒数 |

## 主要接口

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/health` | 健康检查、当前交付形态与能力表、星座与题库规模、容器池状态 |
| POST | `/internal/bus` | 星上 `satctl` 的总线入口（仅容器网段与回环可达） |
| GET | `/api/link?token=...` | 队伍当前链路参数、目标星与 AOS/LOS |
| GET | `/api/orbits` | 三轨道同屏数据 |
| GET | `/api/topology?orbit=all` | 三轨道混合星座拓扑（含跨轨道 ISL）；也可指定单一轨道 |
| GET | `/api/universe` | 20 星快照、三层覆盖圈与直连统计 |
| GET | `/api/contact?sat=G02` | 单星直连窗口：是否直连、`los_in_sec`（还能撑多久）、`aos_in_sec`（下次进场）与仿真倍速；GEO 无 LOS 返回 `null` |
| GET | `/api/net/topology` | 逻辑 IP 全网视图（`10.32.0.0/16`）：节点编址 + 由轨道实时算出的路由表；测控站为硬边界 |
| POST | `/api/net/shell` | 用户态网络 shell：`ip route` / `ping <ip>` / `nc <ip>` / `help`，连通性按轨道算 |
| GET | `/api/net/telemetry?sat=` | 测控站 CCSDS 只读遥测帧（隔离网唯一出口，`access=READ_ONLY`） |
| GET | `/api/rf/status?token=` | 无线对抗态势：干扰机链路预算评估、被压制星、GNSS 可见星与定位解算 |
| POST | `/api/rf/jam` | 开/关干扰机（`band=sband` 上行压制目标星；`band=l1` 压制导航接收机） |
| POST | `/api/rf/spoof` | 注入/撤销 GNSS 星历欺骗（北/东/天偏移 km、钟偏 μs） |
| POST | `/api/rf/reset` | 清空本队干扰机与欺骗状态 |
| POST | `/api/orbit` | 切换当前链路轨道 |
| POST | `/api/probe` | 向已知卫星发探针，回传多跳邻居与 ISL 链路 |
| GET | `/api/bus?token=...&sat=...` | 该星三舱攻击链状态、姿态遥测与阶段得分 |
| POST | `/api/bus/reset` | 地面干预：复位当前目标星姿控舱 |
| GET | `/api/track?orbit=leo` | 轨道地面轨迹 |
| GET | `/api/challenges` | 20 颗星的编号与轨道位置（不含载荷类型/题目名） |
| POST | `/api/register` | 建立身份：队名 + 口令，分配代理端口与该队全题 flag |
| POST | `/api/login` | 登录：口令校验通过后返回 token、代理端口、已识别星 |
| POST | `/api/team` | 匿名建队（脚本与回归用，不产生可登录账号） |
| POST | `/api/challenge` | 切换目标星（未识别的星返回 403，自动切轨道） |
| POST | `/api/submit` | 提交指定题 flag |
| POST | `/api/reset` | 重置指定题并作废旧 flag |
| GET | `/api/state?token=...` | 队伍进度与事件 |
| GET | `/api/events?limit=50` | 审计事件 |
| GET | `/api/teacher/summary` | 教师端汇总 |
| GET | `/api/teacher/export.csv` | 教师端成绩导出 |
| WS | `/ws` | 态势与全轨道参数推送 |

链路代理端口从 `19000` 起分配最小空闲端口（池满返回 503）。防火墙需放行 `18080` 与代理端口池（默认 `19000-19020`，可用 `RANGE_PROXY_PORT_LIMIT` 调整，需与防火墙一致）。

## 目录

```
app/config.py       轨道/星座/端口/仿真参数
app/challenges.py   20 道题注册表（星-题映射）
app/orbit.py        唯一的物理真相源（SGP4 + 解析轨道 + ISL 路由）
app/link_proxy.py   每会话用户态链路代理（星地 + 多跳 ISL）
app/target.py       五类载荷靶标服务
app/main.py         FastAPI 控制面与判分
static/             Web 态势与攻击终端（Three.js 已本地化，离线可用）
docs/               演示脚本、实验手册
docs/screenshots/   README 页面截图
tests/              端到端集成测试（含过境切换测试）
```

## 范围说明

这是**链路/协议级数字孪生**，不是射频仿真。轨道与链路损伤在软件层真实作用于数据流，但不模拟调制解调、天线方向图或 SDR 半实物。真 SDR 接入是后续扩展方向。

## 文档与测试

- `docs/演示脚本.md`：5 分钟现场演示流程（含过境切换）
- `docs/实验手册_v0.1.md`：题型教学说明、writeup 与修复建议
- `tests/integration_test.py`：三轨道、一星一题、五类模拟载荷与判分闭环
- `tests/target_test.py`：真实主机靶机（G05）的链路透传与判分（需靶机已部署）
- `tests/handover_test.py`：跨过境的会话检查点迁移回归测试

## License

MIT © 2026 MikaYurisaki
