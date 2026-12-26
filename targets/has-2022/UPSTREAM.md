# HaaS 2022 官方题源说明

本目录的三道题来自 **Hack-a-Sat 3 Qualifier 2022 官方公开仓库**：

- 仓库：<https://github.com/cromulencellc/hackasat-qualifier-2022>
- 分支：`release`
- 固定提交：`80f9c4b5019edb2c375f72c835ffa42da1ba1252`
- 许可证：MIT（原仓库 `LICENSE.md` 见本目录 `LICENSE.upstream.md`）

## 原样保留的官方源码

| 题 | 上游目录 | 本地目录 | 说明 |
|---|---|---|---|
| Black Hole | `black_hole/` | `black_hole/` | 官方 challenge + solver 全量；`<slug>/solve_ref.py` 仅作端到端验证客户端 |
| Fun in the Sun | `sunfun/` | `sunfun/` | 官方 challenge + static + solver 全量；`<slug>/solve_ref.py` 仅作验证客户端 |
| Once Unop a Dijkstar | `dijkstar/challenge/`、`dijkstar/solver/` | `dijkstar/challenge/`、`dijkstar/solver/` | 官方 challenge + solver 全量；未复制与运行无关的 `dijkstar/static/`、`dijkstar/source/` |

以上 39 个官方文件按原始 Git blob 写入（保留 LF 换行与原始可执行位），已逐字节校验一致；文件 SHA-256 清单见 `SHA256SUMS.upstream`。只新增了根目录的 `solve_ref.py` 与说明/清单文件，没有改动任何 `challenge/` 或 `solver/` 内的官方文件。

> `executable_files.txt` 记录了上游可执行文件（`challenge/chal.py`、`dijkstar/challenge/test.sh`、`dijkstar/challenge/once_unop_a_dijkstar` 等），同步到 Linux 服务器时用于恢复可执行位。

## 运行环境说明（不改官方源码）

1. **black_hole**
   - 官方 challenge：`challenge/chal.py`（原样），只依赖 Python 标准库 + numpy。
   - 线上复用项目 `.venv` 的 Python 与 numpy 1.26.4（官方 requirements.txt 固定为 numpy==1.22.3；实际只使用 `np.random.permutation`，代码未改）。
   - 官方源码里有 `FLAG` 环境变量；bridge 注入本队 `SATCTF{...}`，直接输出，不做拼接或改写。

2. **sunfun**
   - 官方 challenge：`challenge/challenge.py`（原样），从当前工作目录读取 `sat.tle`、`de440s.bsp`；运行目录指向官方 `static/`（两文件均在官方 static 内），脚本仍从 `challenge/challenge.py` 启动。
   - 官方 requirements.txt 写 `numpy`、`skyfield`。项目主环境 skyfield 1.18 缺少 `wgs84`，因此新增隔离依赖目录 `runtime/skyfield149/`（从 PyPI 官方 `skyfield-1.49-py3-none-any.whl` 解包，SHA-256 `4986b7d5368f159050106282dec0f97e193c32689605ee4077d7d49465aaf13e`），bridge 仅对该题设置 `PYTHONPATH` 指向它；不升级/不改动主环境 skyfield。
   - 该题的 `sat.tle` / `de440s.bsp` 未改。

3. **dijkstar**
   - 官方 challenge：`challenge/challenge.py`（原样），通过 `/challenge/test.sh` 调用同目录的官方二进制 `once_unop_a_dijkstar`。
   - 官方 Dockerfile 依赖已废弃的 `python-dev` apt 包，2026 年无法原样构建；因此不修改官方 Dockerfile，改为在 bridge 中用服务器已有的 `python:3.12-slim` 基础镜像，把官方 `challenge/` **只读**挂载到 `/challenge`，执行 `python3 -u challenge.py`。官方 `test.sh` 中的 `/challenge/...` 绝对路径因此保持成立。
   - 该题不依赖额外 pip 包。

## 与靶场的关系

- 三道题均为 `kind: nc`，端口分别为：`black_hole` 17236、`sunfun` 17237、`dijkstar` 17238；首行均为 `TEAM <team-token>`。
- 按产品确认的“保留原 34 道 + 额外新增 3 道”方案：三道新题作为 **独立题**（不绑定 32 个物理节点，不改 `HAS_NODE_MAP`）出现在题库新分类“HaaS 2022 资格赛”中；原 `spacedb` / `spacerace` / `vaxthesat` 三个待部署占位保留。题库总数 37（34 可做 / 3 待部署）。
- 官方题面未改：`static/has2020.js` 仅新增三条目录信息（名称、模式、说明、来源链接），官方 `challenge/` / `solver/` 文件零改动。
