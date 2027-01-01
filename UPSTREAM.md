# 上游来源与开源合规说明

本项目在自研平台内核之外，兼容接入了 Hack-a-Sat 公开赛题与少量第三方组件。为明确著作权边界，此处逐项列出来源与许可，原始版权头与许可文件均予保留，未作删改。

## 自研部分

- 平台内核：`app/`（轨道、拓扑、链路代理、容器调度、判分、RF/GNSS、IP 网络、占领与蓝军、题目自主接入与合规审核 `challenge_hub.py` 等）
- 前端：`static/`（原生 JavaScript、Three.js 场景、Canvas 2D 拓扑、演练版与题目接入界面样式）
- 自研载荷与靶标：`targets/sat-os/`、`targets/ground-ops/`、`app/target.py` 中的五类协议载荷
- 真值源与配置：`data/`、`app/config.py`、`static/has2020.js`
- 文档与测试：`docs/`、`tests/`

许可：MIT © 2026 MikaYurisaki，见根目录 `LICENSE`。

## 上游赛题

| 目录 | 来源 | 许可 | 保留方式 |
|---|---|---|---|
| `targets/has-2020/` | Hack-a-Sat 2020 Qualifier · <https://github.com/cromulencellc/hackasat-qualifier-2020> | MIT | 保留各文件原有版权头；本平台仅增加节点映射、动态 flag 注入、启动包装与题面表述 |
| `targets/has-2022/` | Hack-a-Sat 3 Qualifier 2022 · <https://github.com/cromulencellc/hackasat-qualifier-2022>（`release` 分支，commit `80f9c4b5019edb2c375f72c835ffa42da1ba1252`） | MIT | 39 个官方文件按原始 blob 逐字节保留，SHA-256 清单见 `targets/has-2022/SHA256SUMS.upstream`，许可全文见 `targets/has-2022/LICENSE.upstream.md`；详细说明见 `targets/has-2022/UPSTREAM.md` |

平台对上游赛题的改造限于外围：题面去 AI 化表述、挂接卫星/地面站节点、按队伍注入动态 flag 与种子、端口桥接、攻破后的姿态后果与态势展示。官方 challenge/solver 核心逻辑未被冒充为自研成果。

## 第三方依赖与运行时资源

| 组件 | 位置 | 许可 | 用途 |
|---|---|---|---|
| Three.js | `static/vendor/three.module.js` | MIT | 三维地球与卫星态势 |
| Skyfield 1.49 | `targets/has-2022/runtime/skyfield149/` | MIT | HaaS 2022 `sunfun` 题隔离运行时（`LICENSE` 随包保留） |
| FastAPI / Uvicorn / sgp4 / numpy 等 | `requirements.txt` | 各自原许可 | 服务端运行时与轨道传播 |

数据来源：`data/constellation.tle` 中 LEO 星基于公开 ISS TLE 派生，其余为教学仿真拟合轨道；`data/groundstations.csv` 为教学用地面站坐标。所有靶标账号、口令、密钥均为虚构教学样例，不涉及任何真实系统凭据。

## 合规口径

对外介绍与申报材料统一表述为：**平台与自研载荷为自主开发；题库层包含自研载荷及按 MIT 许可兼容接入的开源赛题**。不删除上游版权声明，不将上游原样代码登记为自研主体。
