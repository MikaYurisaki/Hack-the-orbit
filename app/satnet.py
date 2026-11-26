"""按需启停的星上容器（sat-os）。

一颗卫星一台容器，随链接建立而创建、随闲置而回收。容器不能出网，唯一
入口是链路代理；容器里的 flag 与会话凭据由平台在建连时注入，因此每队
拿到的封存载荷都是自己的。

没有 docker（比如本地 Windows 开发机）时整层自动退化为空操作，链路代理
回落到 Python 协议引擎，功能不会因此缺失。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time

from . import config

log = logging.getLogger("satnet")

_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _slugify(value: str) -> str:
    return _SAFE.sub("-", str(value)).strip("-.")[:48]


class SatNet:
    """容器池。所有 docker 调用都走子进程，失败一律降级而不是抛错。"""

    def __init__(self) -> None:
        self.enabled = os.environ.get("RANGE_SATOS", "0") == "1"
        self.image = os.environ.get("RANGE_SATOS_IMAGE", "orbit/sat-os:v1")
        self.network = os.environ.get("RANGE_SATOS_NETWORK", "orbit-sat")
        self.api_base = os.environ.get("RANGE_SATOS_API", "http://172.32.0.1:18080")
        self.max_containers = int(os.environ.get("RANGE_SATOS_MAX", "24"))
        self.idle_sec = float(os.environ.get("RANGE_SATOS_IDLE", "1800"))
        self.port = 2323
        # 哪些载荷族已经迁到真容器上。没迁的继续走 Python 协议引擎。
        raw = os.environ.get("RANGE_SATOS_FAMILIES", "ground-station,ccsds-overflow,weak-prng,nav-spoof,isl-route")
        self.families = {f.strip() for f in raw.split(",") if f.strip()}
        raw_sats = os.environ.get("RANGE_SATOS_SATS", "")
        self.sats = {s.strip() for s in raw_sats.split(",") if s.strip()}
        self._pool: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._probe_done = False
        self._docker_ok = False

    # ---------------- docker 原语 ----------------

    async def _docker(self, *args: str, timeout: float = 40.0) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "docker", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return 124, "", "docker timeout"
        return proc.returncode, out.decode("utf-8", "ignore"), err.decode("utf-8", "ignore")

    async def probe(self) -> bool:
        if self._probe_done:
            return self._docker_ok
        self._probe_done = True
        if not self.enabled:
            return False
        rc, out, _ = await self._docker("image", "inspect", self.image, timeout=15)
        self._docker_ok = rc == 0
        if not self._docker_ok:
            log.warning("sat-os image %s missing; falling back to protocol engine", self.image)
        else:
            log.info("sat-os enabled: image=%s network=%s", self.image, self.network)
        return self._docker_ok

    # ---------------- 生命周期 ----------------

    def covers(self, family: str) -> bool:
        """该载荷族是否由容器承接。无 docker 时始终为 False。"""
        if not self.enabled:
            return False
        if family not in self.families:
            return False
        return True

    @staticmethod
    def _key(team_id: str | int, slug: str) -> str:
        return f"{team_id}:{slug}"

    def _name(self, team_id: str | int, slug: str) -> str:
        return f"sat-{_slugify(team_id)}-{_slugify(slug)}"

    async def ensure(self, team_id: str | int, slug: str, env: dict[str, str],
                     family: str, orbit: str) -> tuple[str, int] | None:
        """确保该队该星有容器，返回 (ip, port)；不可用时返回 None。"""
        if not await self.probe():
            return None
        name = self._name(team_id, slug)
        key = self._key(team_id, slug)
        async with self._lock:
            entry = self._pool.get(key)
            if entry and entry["name"] == name:
                rc, _, _ = await self._docker("inspect", "-f", "{{.State.Running}}", name, timeout=12)
                if rc == 0:
                    entry["ts"] = time.time()
                    return entry["ip"], self.port
                self._pool.pop(key, None)
            ip = await self._spawn(team_id, slug, name, env, family, orbit)
            if not ip:
                return None
            self._pool[key] = {"name": name, "ip": ip, "ts": time.time()}
            await self._reap_locked()
            return ip, self.port

    async def _spawn(self, team_id: str | int, slug: str, name: str,
                     env: dict[str, str], family: str, orbit: str) -> str | None:
        await self._docker("rm", "-f", name, timeout=20)
        args = [
            "run", "-d", "--name", name,
            "--network", self.network,
            "--memory", "192m", "--memory-swap", "192m",
            "--cpus", "0.6", "--pids-limit", "96",
            "--read-only",
            "--tmpfs", "/var/satbus:rw,size=4m,uid=0",
            "--tmpfs", "/opt/payload/data:rw,size=8m,uid=1000",
            "--tmpfs", "/opt/payload/sealed:rw,size=1m,uid=0",
            "--tmpfs", "/tmp:rw,size=8m",
            "--tmpfs", "/run:rw,size=4m",
            "--label", "orbit.role=sat-os",
            "--label", f"orbit.team={_slugify(team_id)}",
            "--label", f"orbit.sat={_slugify(slug)}",
            "-e", f"SAT_ID={slug}",
            "-e", f"SAT_ORBIT={orbit}",
            "-e", f"SAT_FAMILY={family}",
            "-e", f"RANGE_API={self.api_base}",
            "-e", f"RANGE_TEAM={team_id}",
        ]
        for k, v in env.items():
            args += ["-e", f"{k}={v}"]
        args.append(self.image)
        rc, out, err = await self._docker(*args, timeout=60)
        if rc != 0:
            log.error("sat-os spawn failed for %s: %s", name, (err or out).strip()[:300])
            return None
        rc, out, _ = await self._docker(
            "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name,
            timeout=15)
        ip = out.strip()
        if rc != 0 or not ip:
            log.error("sat-os %s has no address", name)
            return None
        # 等 TT&C 网关监听上再放行，避免建连瞬间被拒。
        for _ in range(20):
            await asyncio.sleep(0.15)
            rc, _, _ = await self._docker(
                "exec", name, "sh", "-c", "grep -q ':16E3' /proc/net/tcp", timeout=8)
            if rc == 0:
                break
        log.info("sat-os up: %s -> %s:%s", name, ip, self.port)
        return ip

    async def _reap_locked(self) -> None:
        now = time.time()
        stale = [k for k, v in self._pool.items() if now - v["ts"] > self.idle_sec]
        for key in stale:
            entry = self._pool.pop(key)
            await self._docker("rm", "-f", entry["name"], timeout=20)
            log.info("sat-os reaped (idle): %s", entry["name"])
        if len(self._pool) <= self.max_containers:
            return
        order = sorted(self._pool.items(), key=lambda kv: kv[1]["ts"])
        for key, entry in order[: len(self._pool) - self.max_containers]:
            self._pool.pop(key, None)
            await self._docker("rm", "-f", entry["name"], timeout=20)
            log.info("sat-os reaped (capacity): %s", entry["name"])

    async def reap(self) -> None:
        if not self._pool:
            return
        async with self._lock:
            await self._reap_locked()

    async def destroy(self, team_id: str | int, slug: str) -> None:
        key = self._key(team_id, slug)
        async with self._lock:
            entry = self._pool.pop(key, None)
            if entry:
                await self._docker("rm", "-f", entry["name"], timeout=20)

    async def stats(self) -> dict:
        return {"enabled": await self.probe(), "running": len(self._pool),
                "max": self.max_containers,
                "families": sorted(self.families),
                "containers": [v["name"] for v in self._pool.values()]}


SATNET = SatNet()
