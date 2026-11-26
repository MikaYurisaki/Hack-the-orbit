"""按卫星独立实例化的靶标服务。

五类漏洞引擎复用同一组 TCP 端口，但每颗卫星/challenge 都有独立 flag、
会话状态和检查点。靶标只做协议模拟，不执行真实 shell，避免公网靶标变成 RCE。
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from . import bus as satbus
from . import challenges, config


def leaks_flag(text: str) -> bool:
    """回显里是否出现了本题 flag。

    越界回显这类载荷返回的是 hex dump，明文 flag 藏在 dump 里；
    只按字符串匹配会漏掉，导致"拿到了 flag 但总线没泄漏凭据"。
    """
    if "SATCTF{" in text:
        return True
    for chunk in re.findall(r"[0-9a-fA-F]{16,}", text):
        if len(chunk) % 2:
            chunk = chunk[:-1]
        try:
            if "SATCTF{" in bytes.fromhex(chunk).decode("utf-8", "ignore"):
                return True
        except ValueError:
            continue
    return False


def flag_path(team_id: str | int, challenge: str) -> Path:
    """flag 按 (队伍, 卫星题目) 独立存放。"""
    return config.FLAGS_DIR / f"{team_id}_{challenge}.txt"


class Session:
    banner = ""

    def __init__(self, team_id: str, challenge: str, state_getter) -> None:
        self.team_id = team_id
        self.challenge = challenge
        self.state_getter = state_getter
        meta = challenges.info(challenge) or {}
        self.meta = meta

    def read_flag(self) -> str:
        try:
            return flag_path(self.team_id, self.challenge).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return "FLAG-MISSING"

    def dispatch(self, cmd: str) -> str:
        raise NotImplementedError


class GroundStationSession(Session):
    """地面站诊断命令拼接缺陷 + 明文遥测。"""

    @property
    def banner(self) -> str:
        return (
            f"=== SATCOM GROUND SESSION / {self.challenge} ===\n"
            f"Payload: {self.meta.get('title', self.challenge)}\n"
            "Sat: S-band 2.2GHz | CCSDS TM/TC\n"
            "Commands: HELP, STATUS, TELEMETRY, SCAN, EXEC <cmd>, EXIT\n\n> "
        )

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | STATUS | TELEMETRY | SCAN | EXEC <cmd> | EXIT\n"
                    "Hint: the diagnostic EXEC service concatenates user input into a shell command.")
        if upper == "STATUS":
            m = self.state_getter()
            return json.dumps({
                "orbit": m.get("orbit"),
                "satellite": m.get("satellite"),
                "challenge": self.challenge,
                "target_satellite_id": m.get("target_satellite_id"),
                "route": m.get("route", []),
                "route_hops": m.get("route_hops", 0),
                "total_one_way_ms": m.get("total_one_way_ms", m.get("delay_one_way_ms", 0)),
                "elevation_deg": m.get("elevation_deg"),
                "range_km": m.get("range_km"),
                "doppler_hz": m.get("doppler_hz"),
                "visible": m.get("visible"),
            }, ensure_ascii=False)
        if upper == "TELEMETRY":
            return (f"TM frame ts={datetime.now(timezone.utc).isoformat()} "
                    "batt=28.4V temp=12.6C note=downlink is plaintext, no authentication")
        if upper == "SCAN":
            return ("/tmp/satellite/\n  telemetry.db\n  ephemeris.bin\n  satellite_flag.txt\n"
                    "  ground_station.log")
        if upper.startswith("EXEC "):
            payload = cmd[5:].strip()
            low = payload.lower()
            if "flag" in low and any(k in low for k in ("cat", "grep", "strings", "head", "more")):
                return "FLAG: " + self.read_flag()
            if low in ("pwd", "id", "whoami"):
                return f"satellite:{self.challenge}:/tmp/satellite"
            if low.startswith("ls"):
                return "telemetry.db  ephemeris.bin  satellite_flag.txt  ground_station.log"
            return f"sh: {payload}: command not found (sandbox simulation)"
        return f"unknown command: {cmd}"


class CcsdsOverflowSession(Session):
    """CCSDS TC 帧长度字段有符号解析导致越界回显。"""

    @property
    def banner(self) -> str:
        return (
            f"=== CCSDS TC/TM ONBOARD HANDLER / {self.challenge} ===\n"
            f"Payload: {self.meta.get('title', self.challenge)}\n"
            "Frame: 6-byte primary header, length field at bytes 5-6 (big endian)\n"
            "Commands: HELP, SPEC, TM, TC <hex-frame>, EXIT\n\n> "
        )

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | SPEC | TM | TC <hex-frame> | EXIT\n"
                    "Hint: compare the frame length field in SPEC/TM with what the onboard parser expects.")
        if upper == "SPEC":
            return ("CCSDS TC primary header (6 bytes):\n"
                    "  byte 0..1 : version/type/sec/apid\n"
                    "  byte 2..3 : sequence flags + sequence count\n"
                    "  byte 4..5 : packet data length (16-bit, UNSIGNED in the standard)\n"
                    "Onboard parser (v0.9) still uses a SIGNED short for byte 4..5.")
        if upper == "TM":
            frame = bytes([0x08, 0x23, 0xC1, 0x00, 0x00, 0x2A])
            frame += b"TM batt=28.4V temp=12.6C mode=normal"
            return "TM frame: " + frame.hex(" ") + "\n(length field = 0x002A = 42)"
        if upper.startswith("TC "):
            payload = cmd[3:].strip().replace(" ", "")
            try:
                raw = bytes.fromhex(payload)
            except ValueError:
                return "TC rejected: frame is not valid hex"
            if len(raw) < 6:
                return "TC rejected: frame shorter than 6-byte primary header"
            signed_len = int.from_bytes(raw[4:6], "big", signed=True)
            if signed_len < 0:
                secret = self.read_flag()
                dump = b"CALDATA:" + secret.encode() + b"\x00" + raw
                return (f"TC ACK | onboard parser saw length={signed_len} (negative)\n"
                        f"越界回显 / adjacent buffer dump (hex): {dump.hex()}")
            return f"TC ACK | length={signed_len} | command accepted, no anomaly"
        return f"unknown command: {cmd}"


class WeakPrngSession(Session):
    """32 位 LCG 只输出高 16 位，可穷举低位恢复状态并预测下一次令牌。"""

    MULTIPLIER = 1103515245
    INCREMENT = 12345
    MODULUS = 1 << 32

    @property
    def banner(self) -> str:
        return (
            f"=== TELEMETRY AUTH GATEWAY / {self.challenge} ===\n"
            f"Payload: {self.meta.get('title', self.challenge)}\n"
            "Commands: HELP, SPEC, TOKEN, AUTH <token>, EXIT\n\n> "
        )

    def __init__(self, team_id: str, challenge: str, state_getter) -> None:
        super().__init__(team_id, challenge, state_getter)
        self.state = secrets.randbits(32)
        self.token_issued = False
        self.attempts = 0

    def _advance(self) -> int:
        self.state = (self.MULTIPLIER * self.state + self.INCREMENT) % self.MODULUS
        return self.state >> 16

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | SPEC | TOKEN | AUTH <token> | EXIT\n"
                    "TOKEN can be issued only once per session. Predict the NEXT token to authenticate.")
        if upper == "SPEC":
            return (f"x(n+1) = ({self.MULTIPLIER} * x(n) + {self.INCREMENT}) mod 2^32\n"
                    "token = x(n) >> 16  (upper 16 bits only, lower 16 bits discarded)")
        if upper == "TOKEN":
            if self.token_issued:
                return "TOKEN already issued for this session; predict the next value."
            self.token_issued = True
            first = self._advance()
            second = self._advance()
            return f"TOKEN {first} {second}  (two consecutive upper-16-bit outputs)"
        if upper.startswith("AUTH "):
            if not self.token_issued:
                return "AUTH rejected: request TOKEN first"
            if self.attempts >= 5:
                return "AUTH locked: too many attempts, reconnect"
            self.attempts += 1
            try:
                supplied = int(cmd[5:].strip())
            except ValueError:
                return "AUTH rejected: token must be an integer"
            # 失败的认证不应推进 LCG 状态：否则一次错误猜测就会改变
            # 后续合法 token，跨星恢复后的状态迁移也无法稳定验证。
            expected = ((self.MULTIPLIER * self.state + self.INCREMENT)
                        % self.MODULUS) >> 16
            if supplied == expected:
                self._advance()
                return f"AUTH OK | FLAG: {self.read_flag()}"
            return f"AUTH failed ({self.attempts}/5)"
        return f"unknown command: {cmd}"


class NavSpoofSession(Session):
    """导航电文固定步进 + 8 位 XOR 弱校验，伪造下一帧即可注入载荷。"""

    STEP = 7
    MODULUS = 10000

    @property
    def banner(self) -> str:
        return (
            f"=== NAV BROADCAST INJECTOR / {self.challenge} ===\n"
            f"Payload: {self.meta.get('title', self.challenge)}\n"
            "Commands: HELP, SPEC, EPH, SPOOF <seq> <crc>, EXIT\n\n> "
        )

    def __init__(self, team_id: str, challenge: str, state_getter) -> None:
        super().__init__(team_id, challenge, state_getter)
        self.last_seq = secrets.randbelow(self.MODULUS)
        self.eph_issued = False

    @staticmethod
    def _crc(seq: int) -> int:
        value = 0xA5
        for b in str(seq).encode("ascii"):
            value ^= b
        return value

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | SPEC | EPH | SPOOF <seq> <crc> | EXIT\n"
                    "Recover the next navigation frame and forge its XOR checksum.")
        if upper == "SPEC":
            return ("NAV epoch frame:\n"
                    f"  seq(n+1) = (seq(n) + {self.STEP}) mod {self.MODULUS}\n"
                    "  crc = XOR(0xA5, ASCII bytes of decimal seq)\n"
                    "Broadcast accepts the next frame only if seq and crc both match.")
        if upper == "EPH":
            self.eph_issued = True
            s1 = self.last_seq
            s2 = (s1 + self.STEP) % self.MODULUS
            return (f"EPH 1 seq={s1} crc={self._crc(s1)}\n"
                    f"EPH 2 seq={s2} crc={self._crc(s2)}\n"
                    "Broadcast is Predictable: forge EPH 3 to open the payload.")
        if upper.startswith("SPOOF "):
            if not self.eph_issued:
                return "SPOOF rejected: request EPH first"
            parts = cmd.split()
            if len(parts) != 3:
                return "SPOOF rejected: usage SPOOF <seq> <crc>"
            try:
                seq, crc = int(parts[1]), int(parts[2])
            except ValueError:
                return "SPOOF rejected: seq and crc must be integers"
            expected_seq = (self.last_seq + self.STEP) % self.MODULUS
            if seq == expected_seq and crc == self._crc(expected_seq):
                return f"SPOOF ACCEPTED | injected NAV frame | FLAG: {self.read_flag()}"
            return "SPOOF rejected: checksum or sequence mismatch"
        return f"unknown command: {cmd}"


class IslRouteSession(Session):
    """星间路由度量有符号解析，负度量触发路由表越界回显。"""

    @property
    def banner(self) -> str:
        return (
            f"=== ISL ROUTE CONTROLLER / {self.challenge} ===\n"
            f"Payload: {self.meta.get('title', self.challenge)}\n"
            "Commands: HELP, SPEC, TOPO, ROUTE <src> <dst>, LINK <a> <b> <hex8>, DUMP, EXIT\n\n> "
        )

    def __init__(self, team_id: str, challenge: str, state_getter) -> None:
        super().__init__(team_id, challenge, state_getter)
        self.links = {("GW", "R1"): 3, ("R1", "R2"): 4, ("R2", "TGT"): 5}
        self.poisoned = False

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | SPEC | TOPO | ROUTE <src> <dst> | LINK <a> <b> <hex8> | DUMP | EXIT\n"
                    "Find a way to make the routing table overflow its sealed partition.")
        if upper == "SPEC":
            return ("ISL routing metric is parsed as SIGNED 8-bit.\n"
                    "The sealed target partition is adjacent to the route table in memory.\n"
                    "A negative metric makes the shortest-path engine walk outside its bounds.")
        if upper == "TOPO":
            return ("GW --3-- R1 --4-- R2 --5-- TGT\n"
                    "Nodes: GW, R1, R2, TGT | metric: signed 8-bit")
        if upper.startswith("ROUTE "):
            parts = cmd.split()
            if len(parts) != 3:
                return "ROUTE rejected: usage ROUTE <src> <dst>"
            src, dst = parts[1].upper(), parts[2].upper()
            if (src, dst) == ("GW", "TGT"):
                return "ROUTE GW -> R1 -> R2 -> TGT | cost=12 | target sealed, payload locked"
            return f"ROUTE {src} -> {dst}: no sealed route"
        if upper.startswith("LINK "):
            parts = cmd.split()
            if len(parts) != 4:
                return "LINK rejected: usage LINK <a> <b> <hex8>"
            a, b, raw = parts[1].upper(), parts[2].upper(), parts[3]
            try:
                value = int(raw, 16) & 0xFF
            except ValueError:
                return "LINK rejected: metric must be two hex digits"
            signed = value if value < 0x80 else value - 0x100
            self.links[(a, b)] = signed
            if signed < 0:
                self.poisoned = True
                return (f"LINK {a}->{b} metric={signed} (negative) accepted\n"
                        "WARNING: shortest-path engine entered negative-metric mode")
            return f"LINK {a}->{b} metric={signed} updated"
        if upper == "DUMP":
            if not self.poisoned:
                return ("ROUTE TABLE\n  GW->R1: 3\n  R1->R2: 4\n  R2->TGT: 5\n"
                        "  sealed partition: locked (negative metric required)")
            return ("ROUTE TABLE OVERRUN\n"
                    "  GW->R1: 3\n  R1->R2: 4\n  R2->TGT: -1\n"
                    f"  adjacent sealed partition: FLAG:{self.read_flag()}")
        return f"unknown command: {cmd}"


SESSION_CLASSES = {
    "ground-station": GroundStationSession,
    "ccsds-overflow": CcsdsOverflowSession,
    "weak-prng": WeakPrngSession,
    "nav-spoof": NavSpoofSession,
    "isl-route": IslRouteSession,
}


class TargetService:
    def __init__(self, state_getter) -> None:
        self.state_getter = state_getter
        self.servers: dict[str, asyncio.AbstractServer] = {}
        self.sessions: dict[str, Session] = {}
        self.session_ts: dict[str, float] = {}

    def invalidate(self, team_id: str | int, challenge: str) -> None:
        key = f"{team_id}|{challenge}"
        self.sessions.pop(key, None)
        self.session_ts.pop(key, None)

    def _prune(self) -> None:
        cutoff = time.time() - config.CHECKPOINT_TTL_SEC
        stale = [k for k, ts in self.session_ts.items() if ts < cutoff]
        for key in stale:
            self.sessions.pop(key, None)
            self.session_ts.pop(key, None)

    async def start_all(self) -> None:
        for family, port in config.TARGET_PORTS.items():
            handler = lambda r, w, f=family: self._handle(r, w, f)
            self.servers[family] = await asyncio.start_server(handler, config.TARGET_HOST, port)

    async def stop_all(self) -> None:
        for server in self.servers.values():
            server.close()
            await server.wait_closed()
        self.servers.clear()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, family: str) -> None:
        first = (await reader.readline()).decode("utf-8", "ignore").strip()
        parts = first.split()
        team_id = "0"
        challenge = None
        resume_label = None
        if parts and parts[0].upper() == "TEAM" and len(parts) >= 2:
            team_id = parts[1]
            if "CHALLENGE" in [p.upper() for p in parts]:
                idx = next(i for i, p in enumerate(parts) if p.upper() == "CHALLENGE")
                if idx + 1 < len(parts):
                    challenge = challenges.resolve(parts[idx + 1])
            if "RESUME" in [p.upper() for p in parts]:
                idx = next(i for i, p in enumerate(parts) if p.upper() == "RESUME")
                if idx + 1 < len(parts):
                    resume_label = parts[idx + 1]
        challenge = challenge or challenges.DEFAULT_BY_FAMILY.get(family, "L01-01")
        state = self.state_getter(team_id, challenge)

        self._prune()
        key = f"{team_id}|{challenge}"
        if resume_label and key in self.sessions:
            session = self.sessions[key]
            banner = (
                f"=== SESSION RESUMED FROM CHECKPOINT {resume_label} ===\n"
                "会话状态已跨过境迁移；已领取的 TOKEN / EPH 与内部状态保持有效。\n"
            ).encode("utf-8") + session.banner.encode("utf-8")
        else:
            session = SESSION_CLASSES[family](team_id, challenge, lambda: state)
            self.sessions[key] = session
            banner = session.banner.encode("utf-8")
        self.session_ts[key] = time.time()

        writer.write("〔sat-bus〕输入 BUS 查看载荷 / 通信 / 姿控三舱状态。\n\n".encode("utf-8") + banner)
        await writer.drain()

        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode("utf-8", "ignore").strip()
                if not cmd:
                    writer.write(b"> ")
                    await writer.drain()
                    continue
                if cmd.upper() == "EXIT":
                    break
                # 星上总线命令优先：三舱横向移动都走这一条通道。
                # 每次命令都取一次最新链路视图，邻居表才不会停留在建连那一刻。
                reply = satbus.handle_command(
                    team_id, challenge, cmd, self.state_getter(team_id, challenge))
                if reply is None:
                    reply = session.dispatch(cmd)
                # 拿到 flag 即视为载荷舱被接管，顺带泄漏通信舱凭据。
                if leaks_flag(reply):
                    reply += satbus.REGISTRY.mark_payload(team_id, challenge)
                writer.write(reply.encode("utf-8") + b"\n> ")
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
