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

from . import challenges, config


class LinkProxy:
    def __init__(self, state_getter, challenge_getter=None):
        self.state_getter = state_getter
        self.challenge_getter = challenge_getter or (lambda team_id: "L01-01")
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
        ctx = dict(state)
        route_map = state.get("challenge_routes") or {}
        route = route_map.get(slug) or {}
        meta = challenges.info(slug) or {}
        family = challenges.family_of(slug)
        isl_ms = float(route.get("delay_ms", 0.0) or 0.0)
        ctx.update({
            "challenge": slug,
            "challenge_title": meta.get("title", slug),
            "target_family": family,
            "target_satellite_id": slug,
            "target_satellite": route.get("target_label") or meta.get("satellite_label") or slug,
            "payload": family,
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
    def contact_gate(ctx: dict) -> tuple[bool, str]:
        """接触窗口闸门。

        接入星必须在地面站视野内，并且目标星到接入星的星间跳数在链路预算内。
        第二个条件让"目标飞得更远"这件事真正影响可达性，而不是只改动画颜色。
        """
        if not config.CONTACT_GATE_ENABLED:
            return True, ""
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
        if challenges.backend_of(slug) == "tcp":
            await self._handle_raw(reader, writer, slug)
            return
        metrics = self._context(self.state_getter(), slug)
        resume = self._valid_checkpoint(team_id, slug)
        gate_ok, gate_reason = self.contact_gate(metrics)
        hello = {
            "type": "link",
            "orbit": metrics.get("orbit"),
            "challenge": slug,
            "challenge_title": metrics.get("challenge_title", slug),
            "satellite": metrics.get("satellite"),
            "satellite_id": metrics.get("satellite_id", ""),
            "target_satellite_id": metrics.get("target_satellite_id", ""),
            "target_satellite": metrics.get("target_satellite", ""),
            "payload": metrics.get("payload", ""),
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
        }
        try:
            writer.write(json.dumps(hello).encode() + b"\n")
            if not gate_ok:
                if gate_reason == "too_many_hops":
                    reason = (f"目标星超出星间链路跳数预算（{config.MAX_ISL_HOPS} 跳），"
                              "当前构型下不可达")
                elif gate_reason == "no_contact":
                    reason = "接入星已落到地平线下（LOS）"
                else:
                    reason = "目标星当前没有可用的星间路由"
                if gate_reason == "no_contact":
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

            family = challenges.family_of(slug)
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
                while True:
                    await asyncio.sleep(0.3)
                    cur = self.state_getter()
                    ok, _ = self.contact_gate(self._context(cur, slug))
                    if (not ok
                            or cur.get("handover_seq", 0) != initial_seq
                            or cur.get("orbit") != initial_orbit):
                        return cur

            up = asyncio.create_task(self._pump(reader, target_writer, slug))
            down = asyncio.create_task(self._pump(target_reader, writer, slug))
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
            gate_now, gate_why = self.contact_gate(self._context(cur_state, slug))
            moved = (cur_state.get("handover_seq", 0) != initial_seq
                     or cur_state.get("orbit") != initial_orbit
                     or not gate_now)
            if moved or not cur_state.get("visible", False):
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
        announce: bool = True,
        bandwidth: int | None = None,
    ) -> None:
        """单方向转发：每个数据块都按当下轨道几何注入丢包、带宽与时延。

        announce=False 用于真实主机：平台不往字节流里塞自己的提示文本，
        否则 ssh 客户端会把它们当协议数据，直接报错断开。
        """
        limit = float(bandwidth or config.BANDWIDTH_BYTES_PER_SEC)
        tokens = limit
        last = time.monotonic()
        while True:
            data = await src.read(config.CHUNK_SIZE)
            if not data:
                return
            cur = self._context(self.state_getter(), slug)
            ok, why = self.contact_gate(cur)
            if not ok:
                if announce:
                    try:
                        dst.write(f"\n[LINK LOST] {why}\n".encode())
                        await dst.drain()
                    except Exception:
                        pass
                return
            # 星地段误码叠加每段 ISL 的转发丢包，跳数越多越容易丢。
            hops = int(cur.get("route_hops", 0) or 0)
            per_hop = self._isl_loss(cur)
            loss = 1.0 - (1.0 - cur["loss_probability"]) * ((1.0 - per_hop) ** hops)
            if random.random() < loss:
                continue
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

    async def _handle_raw(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        slug: str,
    ) -> None:
        """真实主机靶机：整条连接做裸字节透传。

        不写 hello、不写握手行、不写 [HANDOVER] 提示 —— 客户端看到的必须是
        原生 OpenSSH，攻击者感知不到平台的存在。链路仿真照旧注入，所以
        "打字有明显的往返延迟"本身就是这条链路真实存在的证据。
        """
        metrics = self._context(self.state_getter(), slug)
        gate_ok, _ = self.contact_gate(metrics)
        target_writer: asyncio.StreamWriter | None = None
        try:
            # 接触窗口外直接重置连接：和真实链路一致，客户端不会收到平台提示。
            if not gate_ok:
                return
            host, port = challenges.target_of(slug)
            try:
                target_reader, target_writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=5.0
                )
            except Exception as exc:
                writer.write(f"[TARGET OFFLINE] {host}:{port} ({exc})\n".encode())
                await writer.drain()
                return
            bandwidth = config.RAW_BANDWIDTH_BYTES_PER_SEC
            up = asyncio.create_task(
                self._pump(reader, target_writer, slug, announce=False, bandwidth=bandwidth)
            )
            down = asyncio.create_task(
                self._pump(target_reader, writer, slug, announce=False, bandwidth=bandwidth)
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
