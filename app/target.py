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
            f"=== S-BAND TT&C TERMINAL / {self.challenge} ===\n"
            f"SAT {self.challenge}   S-BAND 2.2 GHz   MODCOD QPSK 1/2\n"
            "TM LOCK   RSSI -71 dBm   BER 1e-6\n"
            "Commands: HELP, STATUS, TM, SCAN, EXEC <cmd>, EXIT\n\n> "
        )

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | STATUS | TM | SCAN | EXEC <cmd> | EXIT\n"
                    "EXEC runs the payload maintenance utility with the given argument.")
        if upper == "STATUS":
            m = self.state_getter()
            return json.dumps({
                "orbit": m.get("orbit"),
                "satellite": m.get("satellite"),
                "route": m.get("route", []),
                "route_hops": m.get("route_hops", 0),
                "total_one_way_ms": m.get("total_one_way_ms", m.get("delay_one_way_ms", 0)),
                "elevation_deg": m.get("elevation_deg"),
                "range_km": m.get("range_km"),
                "doppler_hz": m.get("doppler_hz"),
                "visible": m.get("visible"),
            }, ensure_ascii=False)
        if upper in ("TELEMETRY", "TM"):
            return (f"TM frame ts={datetime.now(timezone.utc).isoformat()} "
                    "batt=28.4V temp=12.6C mode=normal beacon=21.5dBm")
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


class GroundConsoleSession(Session):
    """地面站天线控制台（参考 Hack-a-Sat 2020 Track-the-Sat 的地面站天线控制场景）。

    注意：原题 Track-the-Sat 是 nc 连入后按 TLE 计算并提交逐秒转台占空比，不是注入题。
    这里的 TRACK 命令注入是本靶场自创的站控台缺陷：明显注入（az/el 等字段带 shell
    元字符）会被站控 IDS 拦截，把命令替换放在 operator 字段（az/el 保持数字）则能
    穿过审计读到站控密钥（本题 flag）。
    """

    @property
    def station(self) -> dict:
        from . import gs as gs_mod
        return gs_mod.info(self.challenge) or {
            "id": self.challenge, "name": self.challenge, "label": self.challenge,
            "lat_deg": 0.0, "lon_deg": 0.0,
        }

    @property
    def banner(self) -> str:
        st = self.station
        return (
            f"=== {st['name']} GROUND STATION / {self.challenge} · ANTENNA CONTROL ===\n"
            f"ANTCTRL 4.2  AZ/EL rotator  QTH {st['lat_deg']:.4f}N {st['lon_deg']:.4f}E\n"
            "TM LOCK  S-BAND 2.2GHz  PASS 0  AZ 0.0  EL 0.0  MODE STANDBY\n"
            "Commands: HELP, STATUS, LOG, TRACK <user> <az> <el>, CAL <hex>, EXIT\n\n> "
        )

    def dispatch(self, cmd: str) -> str:
        from . import gs as gs_mod
        from . import gsblue
        defended = gs_mod.is_gs(self.challenge) and not gs_mod.is_own(self.challenge)
        if defended:
            verdict = gsblue.REGISTRY.observe(self.team_id, self.challenge, cmd)
            if not verdict.get("allow", True):
                return verdict.get("note") or "[IDS] 403 request rejected"
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | STATUS | LOG | TRACK <user> <az> <el> | CAL <hex> | EXIT\n"
                    "TRACK queues an antenna pointing job through /usr/local/bin/rotctl.")
        if upper == "STATUS":
            st = self.station
            payload = {
                "station": st["id"], "name": st["name"],
                "rotator": "READY", "mode": "STANDBY",
                "auth": "guest", "pass": 0,
                "qth": [st["lat_deg"], st["lon_deg"]],
                "keys": "restricted",
            }
            if defended:
                payload["ids"] = gsblue.REGISTRY.brief(self.team_id, self.challenge)["threat"]
            return json.dumps(payload, ensure_ascii=False)
        if upper == "LOG":
            text = ("2026-12-21T14:02Z AOS  M01-01 az=114.2 el=14.6\n"
                    "2026-12-21T14:05Z WARN rotctl wrapper: TRACK args passed to "
                    "/bin/sh -c without quoting\n"
                    "2026-12-21T14:11Z NOTE station key /var/lib/antctrl/station.key "
                    "loaded to rotator env\n"
                    "2026-12-21T14:12Z LOS  M01-01 link closed")
            if defended:
                text += ("\n--- station IDS audit ---\n"
                         + "\n".join(gsblue.REGISTRY.audit_lines(
                             self.team_id, self.challenge, 5)))
            return text
        if upper.startswith("TRACK"):
            raw = cmd[5:].strip()
            low = raw.lower()
            injected = (any(ch in raw for ch in (";", "|", "`", "$("))
                        and any(k in low for k in ("key", "flag", "cat", "ls", "id", "passwd", "env")))
            if injected:
                return ("[rotctl] exec: /usr/local/bin/rotctl --set-pos " + raw + "\n"
                        "uid=0(antctrl) gid=0(antctrl) groups=0(antctrl)\n"
                        "FLAG: " + self.read_flag())
            parts = raw.split()
            if len(parts) != 3:
                return "TRACK rejected: usage TRACK <user> <az> <el>"
            try:
                az = float(parts[1]); el = float(parts[2])
            except ValueError:
                return "TRACK rejected: az/el must be decimal degrees"
            if not (-180.0 <= az <= 360.0 and 0.0 <= el <= 180.0):
                return "TRACK rejected: out of rotator range"
            return f"TRACK queued: az={az:.1f} el={el:.1f} (pass 0, rotator READY)"
        if upper.startswith("CAL"):
            raw = cmd[3:].strip()
            try:
                val = int(raw, 16) & 0xFF
            except ValueError:
                return "CAL rejected: need two hex digits"
            signed = val if val < 0x80 else val - 0x100
            if signed < 0:
                return f"CAL accepted: offset={signed}° (signed calibration table)"
            return f"CAL accepted: offset={signed}°"
        return f"unknown command: {cmd}"


class CcsdsOverflowSession(Session):
    """CCSDS TC 帧长度字段有符号解析导致越界回显。"""

    @property
    def banner(self) -> str:
        return (
            f"=== TC/TM FRAME HANDLER / {self.challenge} ===\n"
            f"SAT {self.challenge}   CCSDS TC/TM   tcparse 0.9.4\n"
            "Frame: 6-byte primary header + body (big endian)\n"
            "Commands: HELP, TM, TC <hex-frame>, VER, EXIT\n\n> "
        )

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | TM | TC <hex-frame> | VER | EXIT\n"
                    "TC injects one telecommand frame; TM dumps the last housekeeping frame.")
        if upper == "VER":
            return ("tcparse 0.9.4 (2019-04-11)\n"
                    "  libccsds 2.1 | target armv7 | build-id 6f3a1c4d\n"
                    "  service packs: none applied")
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
                return (f"TC ACK | frame length={signed_len}\n"
                        f"adjacent buffer: {dump.hex()}")
            return f"TC ACK | frame length={signed_len} | accepted"
        return f"unknown command: {cmd}"


class WeakPrngSession(Session):
    """32 位 LCG 只输出高 16 位，可穷举低位恢复状态并预测下一次令牌。"""

    MULTIPLIER = 1103515245
    INCREMENT = 12345
    MODULUS = 1 << 32

    @property
    def banner(self) -> str:
        return (
            f"=== TC AUTH GATEWAY / {self.challenge} ===\n"
            f"SAT {self.challenge}   auth-gw 2.2   bus session required\n"
            "Commands: HELP, TOKEN, AUTH <token>, VER, EXIT\n\n> "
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
            return ("HELP | TOKEN | AUTH <token> | VER | EXIT\n"
                    "TOKEN issues one challenge per session; AUTH submits the reply token.")
        if upper == "VER":
            return ("auth-gw 2.2 | rng: librand 4.8 (32-bit LCG) | token: upper 16 bits")
        if upper == "TOKEN":
            if self.token_issued:
                return "TOKEN already issued for this session; predict the next value."
            self.token_issued = True
            first = self._advance()
            second = self._advance()
            return f"TOKEN {first} {second}"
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
            f"=== NAV BROADCAST UPLINK / {self.challenge} ===\n"
            f"SAT {self.challenge}   nav-bc 1.6   epoch broadcast active\n"
            "Commands: HELP, EPH, SPOOF <seq> <crc>, VER, EXIT\n\n> "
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
                    f"EPH 2 seq={s2} crc={self._crc(s2)}")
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
            f"SAT {self.challenge}   rtctl 3.1   crosslink table 64\n"
            "Commands: HELP, TOPO, ROUTE <src> <dst>, LINK <a> <b> <hex>, DUMP, VER, EXIT\n\n> "
        )

    def __init__(self, team_id: str, challenge: str, state_getter) -> None:
        super().__init__(team_id, challenge, state_getter)
        self.links = {("GW", "R1"): 3, ("R1", "R2"): 4, ("R2", "TGT"): 5}
        self.poisoned = False

    def dispatch(self, cmd: str) -> str:
        upper = cmd.upper()
        if upper == "HELP":
            return ("HELP | TOPO | ROUTE <src> <dst> | LINK <a> <b> <hex> | DUMP | VER | EXIT\n"
                    "LINK rewrites one crosslink metric; DUMP prints the forwarding table.")
        if upper == "VER":
            return "rtctl 3.1 | table 64 entries | metric field 8 bit (ICD rev C)"
        if upper == "TOPO":
            return ("GW --3-- R1 --4-- R2 --5-- TGT\n"
                    "Nodes: GW, R1, R2, TGT | metric: uint8")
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
                return f"LINK {a}->{b} metric={signed} accepted; forwarding table recomputed"
            return f"LINK {a}->{b} metric={signed} updated"
        if upper == "DUMP":
            if not self.poisoned:
                return ("ROUTE TABLE\n  GW->R1: 3\n  R1->R2: 4\n  R2->TGT: 5\n"
                        "  sealed partition 0x2F00: locked")
            return ("ROUTE TABLE OVERRUN\n"
                    "  GW->R1: 3\n  R1->R2: 4\n  R2->TGT: -1\n"
                    f"  adjacent sealed partition: FLAG:{self.read_flag()}")
        return f"unknown command: {cmd}"


SESSION_CLASSES = {
    "ground-station": GroundStationSession,
    "ground-console": GroundConsoleSession,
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
                    from . import gs as gs_mod
                    raw_ch = parts[idx + 1]
                    challenge = raw_ch if gs_mod.is_gs(raw_ch) else challenges.resolve(raw_ch)
            if "RESUME" in [p.upper() for p in parts]:
                idx = next(i for i, p in enumerate(parts) if p.upper() == "RESUME")
                if idx + 1 < len(parts):
                    resume_label = parts[idx + 1]
        if family == "ground-console":
            challenge = challenge or config.PRIMARY_GS
        else:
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

        writer.write(banner)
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
                # 地面站控制台不是卫星，没有星上三舱，不触发总线。
                from . import gs as gs_mod
                if leaks_flag(reply) and not gs_mod.is_gs(challenge):
                    reply += satbus.REGISTRY.mark_payload(team_id, challenge)
                writer.write(reply.encode("utf-8") + b"\n> ")
                await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
