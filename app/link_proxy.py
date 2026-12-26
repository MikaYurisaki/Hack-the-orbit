"""每会话一条用户态星地链路代理。

客户端 -> 本代理 -> 对应载荷靶标服务。每一包数据都按当前轨道几何与
本队选中的目标星注入传播时延、ISL 跳数丢包和带宽限制。LEO 星座发生
服务星切换时，连接被主动断开并保存会话检查点，重连后恢复同一道题的
靶标会话状态（例如已领取的 TOKEN 与 LCG 状态）。
"""

from __future__ import annotations

import asyncio
import json
import random
import time

from . import bus as satbus
from . import challenges, config, gs as gs_mod, gsblue, satnet


class LinkProxy:
    def __init__(self, state_getter, challenge_getter=None, upstream_resolver=None):
        self.state_getter = state_getter
        self.challenge_getter = challenge_getter or (lambda team_id: "L01-01")
        # 由 main 注入：把 (队伍, 卫星) 解析成一台星上容器的地址。
        # 返回 None 表示该星仍由 Python 协议引擎承接。
        self.upstream_resolver = upstream_resolver
        self.servers: dict[int, asyncio.AbstractServer] = {}
        self.checkpoints: dict[str, dict] = {}

    @staticmethod
    def _key(team_id: int, slug: str) -> str:
        return f"{team_id}|{slug}"

    def clear_checkpoint(self, team_id: int, slug: str | None = None) -> None:
        """换题或重置时清除旧检查点，避免跨题恢复会话。"""
        if slug:
            self.checkpoints.pop(self._key(team_id, slug), None)
            return
        prefix = f"{team_id}|"
        for key in list(self.checkpoints):
            if key.startswith(prefix):
                self.checkpoints.pop(key, None)

    @staticmethod
    def _context(state: dict, slug: str) -> dict:
        """把全局轨道快照投影成"本队选中题目"的路由视图。"""
        if gs_mod.is_gs(slug):
            st = gs_mod.info(slug) or {}
            # 地面站控制台走本地控制链路（不走星地几何），始终可连。
            return {
                "ts": state.get("ts", ""),
                "orbit": "ground",
                "orbit_label": "GROUND",
                "satellite": st.get("name", slug),
                "satellite_id": slug,
                "target_satellite_id": slug,
                "target_satellite": st.get("name", slug),
                "challenge": slug,
                "route": [],
                "route_hops": 0,
                "isl_distance_km": 0.0,
                "isl_delay_ms": 0.0,
                "total_one_way_ms": 18.0,
                "delay_one_way_ms": 18.0,
                "elevation_deg": 90.0,
                "range_km": 0.0,
                "doppler_hz": 0.0,
                "visible": True,
                "loss_probability": 0.001,
                "route_status": "ok",
                "handover_seq": 0,
            }
        ctx = dict(state)
        route_map = state.get("challenge_routes") or {}
        route = route_map.get(slug) or {}
        meta = challenges.info(slug) or {}
        family = challenges.family_of(slug)
        isl_ms = float(route.get("delay_ms", 0.0) or 0.0)
        # 只投影链路事实：载荷类型、题目标题都不进选手可见的链路视图。
        ctx.update({
            "challenge": slug,
            "target_satellite_id": slug,
            "target_satellite": route.get("target_label") or meta.get("satellite_label") or slug,
            "route": list(route.get("path", [])),
            "route_hops": int(route.get("hops", 0) or 0),
            "isl_distance_km": float(route.get("distance_km", 0.0) or 0.0),
            "isl_delay_ms": round(isl_ms, 3),
            "total_one_way_ms": round(float(state.get("delay_one_way_ms", 0.0)) + isl_ms, 3),
            "route_status": route.get("status")
            or ("ok" if route.get("available") else ctx.get("route_status") or "no_path"),
        })
        return ctx

    @staticmethod
    def attach_attitude(ctx: dict, team_id: int, slug: str) -> dict:
        """把该星姿控舱的状态并进链路视图。

        指向误差不是界面上的一个数字，而是真的要进丢包与带宽计算：
        增益按 exp(-2.77(θ/θ3dB)^2) 掉，等效丢包同步上升。
        """
        if gs_mod.is_gs(slug):
            ctx = dict(ctx)
            ctx.update({
                "attitude_state": "NOMINAL", "pointing_error_deg": 0.0,
                "beam_width_deg": 3.0, "link_margin_db": 9.0,
                "nominal_margin_db": 9.0, "antenna_gain_db": 0.0,
                "bandwidth_scale": 1.0, "attitude_extra_loss": 0.0,
                "attitude_bandwidth_scale": 1.0, "wheel_rpm": 0.0,
                "wheel_saturated": False, "safe_mode": True, "link_lost": False,
            })
            return ctx
        q = satbus.REGISTRY.quality(team_id, slug)
        ctx = dict(ctx)
        ctx.update({
            "attitude_state": q["attitude_state"],
            "pointing_error_deg": q["pointing_error_deg"],
            "beam_width_deg": q["beam_width_deg"],
            "link_margin_db": q["link_margin_db"],
            "nominal_margin_db": q["nominal_margin_db"],
            "antenna_gain_db": q["gain_db"],
            "bandwidth_scale": q["bandwidth_scale"],
            "attitude_extra_loss": q["extra_loss"],
            "attitude_bandwidth_scale": q["bandwidth_scale"],
            "wheel_rpm": q["wheel_rpm"],
            "wheel_saturated": q["wheel_saturated"],
            "safe_mode": q["safe_mode"],
            "link_lost": q["link_lost"],
        })
        return ctx

    @staticmethod
    def contact_gate(ctx: dict) -> tuple[bool, str]:
        """接触窗口闸门。

        接入星必须在地面站视野内，并且目标星到接入星的星间跳数在链路预算内。
        第二个条件让"目标飞得更远"这件事真正影响可达性，而不是只改动画颜色。
        姿态失控则直接判定失联：天线指向已经偏出可用范围，任何窗口都没用。
        """
        if not config.CONTACT_GATE_ENABLED:
            return True, ""
        if ctx.get("link_lost"):
            return False, "attitude_lost"
        # 余量被指向误差吃穿之后，链路根本建立不起来 —— 不是"慢"，是通不了。
        if float(ctx.get("link_margin_db", 0.0) or 0.0) < -8.0:
            return False, "attitude_degraded"
        if not ctx.get("visible"):
            return False, "no_contact"
        status = ctx.get("route_status", "")
        if status in ("no_path", "too_many_hops", "no_route"):
            return False, status
        return True, ""

    async def start(self, port: int, team_id: int) -> None:
        if port in self.servers:
            return
        handler = lambda r, w: self._handle(r, w, team_id)
        self.servers[port] = await asyncio.start_server(handler, "0.0.0.0", port)

    async def stop_all(self) -> None:
        for server in self.servers.values():
            server.close()
            await server.wait_closed()
        self.servers.clear()

    async def close_port(self, port: int) -> None:
        """关闭单个队伍的代理监听，释放端口给后续新队复用。

        运维清理测试队伍时必须同步关掉旧的 asyncio server，否则
        `start()` 会因为端口仍在 `servers` 中直接返回，新队伍连到
        的仍是已被删除队伍的 handler（读不到 active_challenge）。
        """
        server = self.servers.pop(port, None)
        if not server:
            return
        server.close()
        try:
            await server.wait_closed()
        except Exception:
            pass

    def _valid_checkpoint(self, team_id: int, slug: str) -> dict | None:
        cp = self.checkpoints.get(self._key(team_id, slug))
        if not cp:
            return None
        if time.time() - cp["ts"] > config.CHECKPOINT_TTL_SEC:
            self.checkpoints.pop(self._key(team_id, slug), None)
            return None
        return cp

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, team_id: int) -> None:
        slug = self.challenge_getter(team_id) or "L01-01"
        family = "ground-console" if gs_mod.is_gs(slug) else challenges.family_of(slug)
        if gs_mod.is_attackable(slug):
            # 站控 IDS 的流量侧检测：短时多次重连记 WATCH（只审计，不掐连接）。
            gsblue.REGISTRY.observe_connect(team_id, slug)
        # 两条裸透传通道：真实主机（G05）与星上容器（sat-os）。
        # 容器里跑的是完整 OS，平台不往里塞自己的提示文本。
        if challenges.backend_of(slug) == "tcp" or satnet.SATNET.covers(family):
            await self._handle_raw(reader, writer, slug, team_id,
                                   container=satnet.SATNET.covers(family))
            return
        metrics = self.attach_attitude(self._context(self.state_getter(), slug), team_id, slug)
        resume = self._valid_checkpoint(team_id, slug)
        gate_ok, gate_reason = self.contact_gate(metrics)
        hello = {
            "type": "link",
            "orbit": metrics.get("orbit"),
            "challenge": slug,
            "satellite": metrics.get("satellite"),
            "satellite_id": metrics.get("satellite_id", ""),
            "target_satellite_id": metrics.get("target_satellite_id", ""),
            "target_satellite": metrics.get("target_satellite", ""),
            "route": list(metrics.get("route", [])),
            "route_hops": metrics.get("route_hops", 0),
            "isl_delay_ms": metrics.get("isl_delay_ms", 0.0),
            "total_one_way_ms": metrics.get("total_one_way_ms", metrics.get("delay_one_way_ms", 0.0)),
            "handover_seq": metrics.get("handover_seq", 0),
            "checkpoint_available": bool(resume),
            "visible": metrics["visible"],
            "elevation_deg": metrics["elevation_deg"],
            "range_km": metrics["range_km"],
            "delay_one_way_ms": metrics["delay_one_way_ms"],
            "doppler_hz": metrics["doppler_hz"],
            "route_status": metrics.get("route_status", "ok"),
            "target_visible": bool(metrics.get("target_visible")),
            "next_route_open": metrics.get("next_route_open"),
            "next_route_open_s": metrics.get("next_route_open_s"),
            "next_route_open_target": metrics.get("next_route_open_target"),
            "gate": gate_ok,
            "gate_reason": gate_reason,
            "attitude_state": metrics.get("attitude_state", "NOMINAL"),
            "pointing_error_deg": metrics.get("pointing_error_deg", 0.0),
            "beam_width_deg": metrics.get("beam_width_deg", 3.0),
            "link_margin_db": metrics.get("link_margin_db", 0.0),
            "wheel_rpm": metrics.get("wheel_rpm", 0.0),
            "safe_mode": metrics.get("safe_mode", True),
        }
        try:
            writer.write(json.dumps(hello).encode() + b"\n")
            if not gate_ok:
                if gate_reason == "too_many_hops":
                    reason = (f"目标星超出星间链路跳数预算（{config.MAX_ISL_HOPS} 跳），"
                              "当前构型下不可达")
                elif gate_reason == "no_contact":
                    reason = "接入星已落到地平线下（LOS）"
                elif gate_reason == "attitude_lost":
                    reason = (f"目标星姿态失控（指向偏离 {metrics.get('pointing_error_deg', 0):.0f}°），"
                              "天线主瓣已完全偏离地面站，星地链路中断")
                elif gate_reason == "attitude_degraded":
                    reason = (f"目标星天线指向偏差 {metrics.get('pointing_error_deg', 0):.1f}°，"
                              f"链路余量 {metrics.get('link_margin_db', 0):.1f} dB，链路无法建立")
                else:
                    reason = "目标星当前没有可用的星间路由"
                if gate_reason in ("attitude_lost", "attitude_degraded"):
                    window = "姿态不可控，等待星务安全模式复位或地面干预"
                elif gate_reason == "no_contact":
                    aos = metrics.get("next_aos")
                    window = (f"下一次 AOS {aos[11:19]} UTC"
                              if isinstance(aos, str) and len(aos) >= 19
                              else "请等待下一次过境")
                else:
                    wait = metrics.get("next_route_open_s")
                    forecast_for = metrics.get("next_route_open_target")
                    if forecast_for and forecast_for != slug:
                        wait = None
                    window = (f"下一次可达约 {int(wait)} 秒后（仿真时间）"
                              if isinstance(wait, (int, float))
                              else "请等待目标星进入可达拓扑")
                writer.write(f"[LINK DOWN] {reason}；{window}。\n".encode())
                await writer.drain()
                return
            await writer.drain()

            family = "ground-console" if gs_mod.is_gs(slug) else challenges.family_of(slug)
            target_port = config.TARGET_PORTS.get(family, config.TARGET_PORTS["ground-station"])
            target_reader, target_writer = await asyncio.open_connection(
                config.TARGET_HOST, target_port
            )
            if resume:
                handshake = f"TEAM {team_id} CHALLENGE {slug} RESUME {resume['label']}\n"
            else:
                handshake = f"TEAM {team_id} CHALLENGE {slug}\n"
            target_writer.write(handshake.encode())
            await target_writer.drain()

            initial_seq = metrics.get("handover_seq", 0)
            initial_orbit = metrics.get("orbit")

            async def watch_link() -> dict:
                if gs_mod.is_gs(slug):
                    # 地面站控制链路不依赖星地几何/过境窗口：只有客户端或服务端断开才结束。
                    await asyncio.Event().wait()
                while True:
                    await asyncio.sleep(0.3)
                    cur = self.state_getter()
                    ok, _ = self.contact_gate(
                        self.attach_attitude(self._context(cur, slug), team_id, slug))
                    if (not ok
                            or cur.get("handover_seq", 0) != initial_seq
                            or cur.get("orbit") != initial_orbit):
                        return cur

            up = asyncio.create_task(self._pump(reader, target_writer, slug, team_id))
            down = asyncio.create_task(self._pump(target_reader, writer, slug, team_id))
            watch = asyncio.create_task(watch_link())
            done, pending = await asyncio.wait(
                {up, down, watch}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            for task in done:
                if not task.cancelled():
                    task.exception()

            cur_state = self.state_getter()
            if gs_mod.is_gs(slug):
                moved, gate_now = False, True
            else:
                gate_now, gate_why = self.contact_gate(
                    self.attach_attitude(self._context(cur_state, slug), team_id, slug))
                moved = (cur_state.get("handover_seq", 0) != initial_seq
                         or cur_state.get("orbit") != initial_orbit
                         or not gate_now)
            if not gs_mod.is_gs(slug) and (moved or not cur_state.get("visible", False)):
                label = f"{initial_seq}->{cur_state.get('handover_seq', 0)}"
                self.checkpoints[self._key(team_id, slug)] = {
                    "slug": slug,
                    "label": label,
                    "ts": time.time(),
                    "from": metrics.get("satellite"),
                    "to": cur_state.get("satellite"),
                    "at": cur_state.get("ts"),
                }
                hoop = cur_state.get("handover", {})
                if cur_state.get("orbit") != initial_orbit:
                    reason = "轨道切换"
                    detail = f"{initial_orbit} -> {cur_state.get('orbit')}"
                elif not gate_now:
                    reason = "目标星离开接触窗口"
                    detail = gate_why
                elif moved:
                    reason = "服务星切换"
                    detail = f"{hoop.get('from', '?')} -> {hoop.get('to', '?')}"
                else:
                    reason = "卫星落下 LOS"
                    detail = cur_state.get("satellite", "?")
                notice = (
                    f"\n[HANDOVER] {reason}: {detail}\n"
                    f"[CHECKPOINT] {slug} 会话状态已保存，重新连接即可续接"
                    f"（handover #{cur_state.get('handover_seq', 0)}）。\n"
                )
                writer.write(notice.encode())
                await writer.drain()
        except Exception as exc:
            try:
                writer.write(f"[LINK ERROR] {exc}\n".encode())
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _pump(
        self,
        src: asyncio.StreamReader,
        dst: asyncio.StreamWriter,
        slug: str,
        team_id: int,
        announce: bool = True,
        bandwidth: int | None = None,
    ) -> None:
        """单方向转发：每个数据块都按当下轨道几何注入误码重传、带宽与时延。

        姿态耦合就在这里兑现：指向误差 -> 主瓣增益下降 -> 误码率上升、
        可用带宽下降。误码不静默丢字节（那会把上层协议直接打坏：SSH 会
        MAC 失败断连、nc 会出现缺字），而是等一个 RTO 退避后重传同一块，
        终端上表现为卡顿和吞吐下降；连续重传失败才判定链路失步断开。

        announce=False 用于真实主机：平台不往字节流里塞自己的提示文本，
        否则 ssh 客户端会把它们当协议数据，直接报错断开。
        """
        base_limit = float(bandwidth or config.BANDWIDTH_BYTES_PER_SEC)
        limit = base_limit
        tokens = limit
        last = time.monotonic()
        while True:
            data = await src.read(config.CHUNK_SIZE)
            if not data:
                return
            cur = self.attach_attitude(self._context(self.state_getter(), slug), team_id, slug)
            ok, why = self.contact_gate(cur)
            if not ok:
                await self._link_lost(dst, why, announce)
                return
            # 链路层误码：按块判定；误码 -> RTO 退避重传（阻塞而不是丢数据）。
            attempts = 0
            while True:
                loss = self._block_loss(cur)
                if loss <= 0 or random.random() >= loss:
                    break
                attempts += 1
                if attempts > config.LINK_MAX_RETRIES:
                    await self._link_lost(dst, "link_error", announce)
                    return
                await asyncio.sleep(self._rto_seconds(cur, attempts))
                cur = self.attach_attitude(
                    self._context(self.state_getter(), slug), team_id, slug)
                ok, why = self.contact_gate(cur)
                if not ok:
                    await self._link_lost(dst, why, announce)
                    return
            # 天线增益掉多少，可用带宽就掉多少（同一条链路预算）。
            limit = max(200.0, base_limit * float(cur.get("attitude_bandwidth_scale", 1.0) or 1.0))
            now = time.monotonic()
            tokens = min(limit, tokens + (now - last) * limit)
            last = now
            if tokens < len(data):
                await asyncio.sleep((len(data) - tokens) / limit)
                tokens = 0.0
            else:
                tokens -= len(data)
            # 传播时延 = 星地斜距时延 + ISL 各跳传播与处理时延。
            await asyncio.sleep(float(cur.get(
                "total_one_way_ms", cur["delay_one_way_ms"]
            )) / 1000.0)
            dst.write(data)
            await dst.drain()

    @staticmethod
    def _block_loss(cur: dict) -> float:
        """单块误码概率：星地段 × 每跳 ISL 转发 × 姿态指向额外误码。"""
        hops = int(cur.get("route_hops", 0) or 0)
        per_hop = LinkProxy._isl_loss(cur)
        loss = 1.0 - (1.0 - float(cur.get("loss_probability", 0.0))) * ((1.0 - per_hop) ** hops)
        extra = float(cur.get("attitude_extra_loss", 0.0) or 0.0)
        return max(0.0, 1.0 - (1.0 - loss) * (1.0 - extra))

    @staticmethod
    def _rto_seconds(cur: dict, attempt: int) -> float:
        """重传超时：基准 + 两倍传播时延，按 attempt 指数退避并加抖动。"""
        prop = float(cur.get("total_one_way_ms", cur.get("delay_one_way_ms", 0.0)) or 0.0) / 1000.0
        cap = min(config.LINK_RTO_MAX_SEC,
                  (config.LINK_RTO_BASE_SEC + 2.0 * prop) * (2 ** (attempt - 1)))
        return cap * random.uniform(0.85, 1.15)

    async def _link_lost(self, dst: asyncio.StreamWriter, why: str, announce: bool) -> None:
        """链路断开回执。announce=False 的真实主机通道不写任何提示文本。"""
        if not announce:
            return
        if why == "attitude_lost":
            detail = "姿态失控，天线指向偏出可用范围"
        elif why == "link_error":
            detail = "连续重传失败，链路失步（误码超过链路预算）"
        else:
            detail = why
        try:
            dst.write(f"\n[LINK LOST] {detail}\n".encode())
            await dst.drain()
        except Exception:
            pass

    async def _handle_raw(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        slug: str,
        team_id: int,
        container: bool = False,
    ) -> None:
        """真实主机靶机：整条连接做裸字节透传。

        不写 hello、不写握手行、不写 [HANDOVER] 提示 —— 客户端看到的必须是
        原生 OpenSSH，攻击者感知不到平台的存在。链路仿真照旧注入，所以
        "打字有明显的往返延迟"本身就是这条链路真实存在的证据。
        """
        metrics = self.attach_attitude(self._context(self.state_getter(), slug), team_id, slug)
        gate_ok, _ = self.contact_gate(metrics)
        target_writer: asyncio.StreamWriter | None = None
        try:
            # 接触窗口外不能静默断线：nc 用户只会看到 Connection closed，
            # 无从判断是目标没上线还是链路没窗口。这里给一行 ASCII 回执，
            # 避免在 Windows 终端里出现 UTF-8 中文乱码。
            if not gate_ok:
                writer.write(
                    f"[LINK DOWN] {gate_reason or 'no_contact'}: target outside contact window; "
                    "wait for AOS / route.\n".encode()
                )
                await writer.drain()
                return
            if container:
                # 首次接入要等星上容器起来（几秒）。先回一行链路事件，
                # 别让选手以为端口没通；措辞按真实上行同步写。
                try:
                    writer.write(b"[LINK] uplink sync ...\n")
                    await writer.drain()
                except Exception:
                    pass
                metrics_now = self.attach_attitude(
                    self._context(self.state_getter(), slug), team_id, slug)
                target = await self.upstream_resolver(
                    team_id, slug, challenges.family_of(slug),
                    metrics_now.get("orbit") or "leo")
                if not target:
                    writer.write(b"[TARGET OFFLINE] satellite payload container unavailable\n")
                    await writer.drain()
                    return
                host, port = target
            else:
                host, port = challenges.target_of(slug)
            try:
                target_reader, target_writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=5.0
                )
            except Exception as exc:
                writer.write(f"[TARGET OFFLINE] {host}:{port} ({exc})\n".encode())
                await writer.drain()
                return
            bandwidth = (config.BANDWIDTH_BYTES_PER_SEC if container
                         else config.RAW_BANDWIDTH_BYTES_PER_SEC)
            # 容器里的 TT&C 是行式协议，平台可以照常宣告链路事件；
            # 真实主机的 ssh 客户端不行，会把提示文本当成协议数据。
            announce = container
            up = asyncio.create_task(
                self._pump(reader, target_writer, slug, team_id, announce=announce, bandwidth=bandwidth)
            )
            down = asyncio.create_task(
                self._pump(target_reader, writer, slug, team_id, announce=announce, bandwidth=bandwidth)
            )
            done, pending = await asyncio.wait(
                {up, down}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            for task in done:
                if not task.cancelled():
                    task.exception()
        except Exception:
            pass
        finally:
            if target_writer is not None:
                target_writer.close()
                try:
                    await target_writer.wait_closed()
                except Exception:
                    pass
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _isl_loss(state: dict) -> float:
        """从当前轨道快照读取单跳 ISL 丢包率。"""
        return float(state.get("isl_loss_per_hop", config.ISL_LOSS_PER_HOP))
