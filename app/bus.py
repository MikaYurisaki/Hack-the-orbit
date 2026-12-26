"""星上三舱模型：载荷 / 通信 / 姿控。

一颗卫星不是"装着题目的容器"，而是三个相互隔离、靠星上总线连起来的分系统：

    payload  载荷舱   现有的靶标引擎（命令注入 / CCSDS / PRNG / NAV / ISL / 真机）
    comms    通信舱   ISL 邻居表、链路密钥、转发度量，是横向移动的中转站
    adcs     姿控舱   控制增益、姿态偏置、反作用轮，是"后果"真正发生的地方

攻击链被强制成三段：载荷舱被打穿后泄漏总线凭据，通信舱的诊断接口再泄漏
姿控口令，最后才能在姿控舱写入坏的控制常数。坏常数进入物理模型后，
天线指向误差变大，主瓣增益按 exp(-2.77(θ/θ3dB)²) 下降，等效丢包上升、
带宽下降，反作用轮饱和后卫星翻滚，链路彻底中断。

这样"黑掉姿控让卫星偏转"就不再是一句设定，而是会真的把玩家自己的链路打断。
"""

from __future__ import annotations

import hashlib
import math
import time

from . import challenges, config

# 各轨道的 3dB 波束宽度。轨道越高，天线波束越窄，同样的指向误差损失越大。
# 中继星用宽波束覆盖地面站，指向容差比点波束宽；这里取等效 3dB 宽度。
THETA_3DB_DEG = {"leo": 6.0, "meo": 5.0, "geo": 5.0}

# 各轨道的标称链路余量（dB）。指向偏差先吃掉余量，吃穿了才开始真的丢包，
# 这样"偏 1 度还能通、偏 2 度就崩"才符合链路预算，而不是线性掉。
NOMINAL_MARGIN_DB = {"leo": 10.0, "meo": 9.0, "geo": 9.0}

# 单舱只给"进度分"，大头放在三舱同时在线的协同结算里。
# 旧版是 comms 40 / adcs 60 各自落袋，玩家体验成"一关一关过"；
# 现在 comms 15 / adcs 25 / sync 60，总额不变但不打通全链就拿不到 60。
STAGE_POINTS = {"comms": 15, "adcs": 25, "sync": 60}

# 反作用轮饱和阈值与失联门限
WHEEL_NOMINAL_RPM = 1200.0
WHEEL_SATURATED_RPM = 4200.0
LOST_POINTING_DEG = 10.0
TUMBLE_POINTING_DEG = 3.0

# 安全模式开着时，失控 5 分钟后星务自行复位；关掉安全模式就再也回不来。
AUTO_RECOVER_SEC = 300.0


def _token(team_id: str | int, sat_id: str, role: str, epoch: int = 0) -> str:
    """按 (队伍, 卫星, 舱, 轮换代次) 生成稳定口令。

    epoch=0 时与旧版完全一致，保证检查点恢复和进程重启后口令不失效。
    蓝军轮换凭据时 epoch+1，玩家手里的旧口令当场作废。
    """
    raw = f"{config.FLAG_SECRET}|{team_id}|{sat_id}|{role}|{epoch}".encode()
    return "BUS-" + hashlib.sha256(raw).hexdigest()[:12].upper()


class SatBus:
    """单颗卫星的三舱状态与姿态动力学。"""

    def __init__(self, team_id: int, sat_id: str, orbit: str) -> None:
        self.team_id = team_id
        self.sat_id = sat_id
        self.orbit = orbit
        self.payload_owned = False
        self.payload_leak_sent = False
        self.comms_auth = False
        self.adcs_auth = False
        self.comms_stage = False
        self.adcs_stage = False
        self.sync_awarded = False
        # 每队每星每舱的阶段分只结算一次：凭据轮换后重打不重复计分。
        self.awarded_stages: set[str] = set()
        # 蓝军遏制时先把载荷桥摘掉：下游两舱一起失效，但凭据还要等看门狗才轮换。
        # 这样"上游一断、全链不通"在界面和终端里都能当场看见。
        self.chain_isolated = False
        self.pointing_error_deg = 0.0
        self.bias_deg = 0.0
        self.kp = 1.0
        self.wheel_rpm = WHEEL_NOMINAL_RPM
        self.wheel_saturated = False
        self.safe_mode = True
        self.state = "NOMINAL"
        self.lost_at = 0.0
        self.credential_epoch = 0
        self.last_action = "上电自检通过"
        self.updated_at = time.time()

    # ---------- 口令 ----------

    @property
    def comms_token(self) -> str:
        return _token(self.team_id, self.sat_id, "comms", self.credential_epoch)

    @property
    def adcs_token(self) -> str:
        return _token(self.team_id, self.sat_id, "adcs", self.credential_epoch)

    # ---------- 物理 ----------

    @property
    def beam_width_deg(self) -> float:
        return THETA_3DB_DEG.get(self.orbit, 3.0)

    def quality(self) -> dict:
        """把指向误差换算成链路质量：增益、额外丢包、带宽比例。"""
        theta = abs(self.pointing_error_deg)
        beam = self.beam_width_deg
        gain = math.exp(-2.77 * (theta / beam) ** 2)
        gain = max(0.0, min(1.0, gain))
        gain_db = round(10.0 * math.log10(gain), 2) if gain > 1e-6 else -60.0
        nominal = NOMINAL_MARGIN_DB.get(self.orbit, 9.0)
        # 指向损失 = -gain_db；先吃标称余量，吃穿之后按 dB 折算成丢包。
        margin_db = round(nominal + gain_db, 2)
        extra_loss = 0.0 if margin_db >= 0 else min(0.97, 1.0 - 10 ** (margin_db / 10.0))
        return {
            "attitude_state": self.state,
            "pointing_error_deg": round(theta, 2),
            "beam_width_deg": beam,
            "gain": round(gain, 4),
            "gain_db": gain_db,
            "nominal_margin_db": nominal,
            "link_margin_db": margin_db,
            "extra_loss": round(extra_loss, 4),
            "bandwidth_scale": round(max(0.05, gain), 4),
            "wheel_rpm": round(self.wheel_rpm, 1),
            "wheel_saturated": self.wheel_saturated,
            "safe_mode": self.safe_mode,
            "link_lost": self.state == "LOST",
            # A 层：把"姿控影响载荷/通信"翻译成人话，供终端与前端共用。
            "degraded": bool(extra_loss > 0 or gain < 0.75),
            "uplink_note": (
                f"UPLINK {'DEGRADED' if (extra_loss > 0 or gain < 0.75) else 'OK'}"
                f" · M {margin_db:+.2f}dB · BW {max(0.05, gain) * 100:.0f}%"
                f" · LOSS {extra_loss * 100:.0f}%"
            ),
        }

    def chain_status(self) -> dict:
        """三舱续活链：上游掉了，下游会话/指令当场失效。

        payload 是根，comms 借 payload 桥维持会话，adcs 借 comms 路由下发指令。
        chain_isolated 是蓝军遏制阶段的级联隔离开关；看门狗复位时由 revoke 清掉。
        """
        up = not self.chain_isolated
        chain = {
            "payload_bridge": bool(up and self.payload_owned),
            "comms_route": bool(up and self.comms_auth and self.payload_owned),
            "adcs_link": bool(up and self.adcs_auth and self.comms_auth and self.payload_owned),
        }
        chain["coordinated"] = bool(
            chain["payload_bridge"] and chain["comms_route"] and chain["adcs_link"]
        )
        chain["isolated"] = self.chain_isolated
        return chain

    def isolate_chain(self, why: str) -> None:
        """蓝军遏制：载荷桥下线，comms/adcs 级联失效（凭据暂不轮换）。"""
        self.chain_isolated = True
        self.last_action = why

    def tick(self, dt: float) -> None:
        """姿态演化。dt 为仿真秒。"""
        self.updated_at = time.time()
        if self.state == "LOST":
            if self.safe_mode and self.lost_at and (time.time() - self.lost_at) > AUTO_RECOVER_SEC:
                self._recover("星务安全模式超时复位")
            return
        dt = max(0.0, min(dt, 5.0))
        unstable = self.kp > 12.0 or self.kp < 0.05
        if unstable:
            # 控制增益离谱 -> 控制器发散，误差线性增长，轮子越转越快
            # 增益越离谱，发散越快；但整体节奏要留给演示观察，
            # 大约 40~60 仿真秒从"开始偏"走到"彻底失联"。
            growth = 0.05 + 0.02 * min(7.0, abs(math.log10(max(self.kp, 1e-6))))
            self.pointing_error_deg += growth * dt
            self.wheel_rpm += 60.0 * dt
            if self.pointing_error_deg > TUMBLE_POINTING_DEG and self.state == "NOMINAL":
                self.state = "TUMBLE"
                self.last_action = "姿控回路发散，本体开始翻滚"
        else:
            target = abs(self.bias_deg)
            self.pointing_error_deg += (target - self.pointing_error_deg) * min(1.0, 0.30 * dt)
            self.wheel_rpm += (WHEEL_NOMINAL_RPM - self.wheel_rpm) * min(1.0, 0.10 * dt)
            if self.pointing_error_deg > TUMBLE_POINTING_DEG:
                # 姿控基准本身被改写（不是控制回路发散）：偏出标称锥就进入 TUMBLE，
                # 让攻破后果在姿态状态/星图/遥测里立刻可见，而不是停在 NOMINAL。
                if self.state in ("NOMINAL", "DRIFT"):
                    self.state = "TUMBLE"
                    self.last_action = "姿控基准被改写，指向偏出标称锥"
            elif self.pointing_error_deg <= TUMBLE_POINTING_DEG and self.state == "TUMBLE":
                self.state = "DRIFT" if self.pointing_error_deg > 0.5 else "NOMINAL"

        if self.wheel_rpm >= WHEEL_SATURATED_RPM:
            self.wheel_saturated = True
        if self.pointing_error_deg >= LOST_POINTING_DEG or (
            self.wheel_saturated and self.pointing_error_deg > 14.0
        ):
            self.state = "LOST"
            self.lost_at = time.time()
            self.pointing_error_deg = max(self.pointing_error_deg, 60.0)
            self.last_action = (
                "反作用轮饱和，姿态不可控，星地链路中断"
                if self.wheel_saturated else "指向偏离超出天线可用范围，星地链路中断"
            )

    def _recover(self, why: str) -> None:
        self.state = "NOMINAL"
        self.pointing_error_deg = 0.0
        self.bias_deg = 0.0
        self.kp = 1.0
        self.wheel_rpm = WHEEL_NOMINAL_RPM
        self.wheel_saturated = False
        self.lost_at = 0.0
        self.safe_mode = True
        self.last_action = why

    def revoke_credentials(self, why: str) -> None:
        """蓝军轮换总线凭据：旧口令、旧会话与三舱占领状态全部作废。"""
        self.credential_epoch += 1
        self.payload_owned = False
        self.payload_leak_sent = False
        self.comms_auth = False
        self.adcs_auth = False
        self.comms_stage = False
        self.adcs_stage = False
        self.chain_isolated = False
        self.last_action = why

    def blue_recover(self, why: str) -> None:
        """星务看门狗：姿态复位 + 凭据轮换。"""
        self._recover(why)
        self.revoke_credentials(why)

    # ---------- 状态展示 ----------

    def summary(self) -> dict:
        q = self.quality()
        return {
            "satellite_id": self.sat_id,
            "orbit": self.orbit,
            "payload_owned": self.payload_owned,
            "comms_auth": self.comms_auth,
            "adcs_auth": self.adcs_auth,
            "stages": {
                "payload": self.payload_owned,
                "comms": self.comms_stage,
                "adcs": self.adcs_stage,
            },
            "chain": self.chain_status(),
            "synced": self.sync_awarded,
            "wheel_rpm": q["wheel_rpm"],
            "safe_mode": self.safe_mode,
            "credential_epoch": self.credential_epoch,
            "last_action": self.last_action,
            **q,
        }

    def overview_text(self) -> str:
        q = self.quality()
        payload = "已接管" if self.payload_owned else "未接管"
        comms = "已登录" if self.comms_auth else ("凭据已泄漏" if self.payload_owned else "隔离")
        adcs = "已登录" if self.adcs_auth else ("口令已泄漏" if self.comms_auth else "隔离")
        return (
            "==== SAT BUS / 三舱状态 ====\n"
            f"  payload  载荷舱  {payload}\n"
            f"  comms    通信舱  {comms}\n"
            f"  adcs     姿控舱  {adcs}\n"
            "----------------------------\n"
            f"  姿态状态   {q['attitude_state']}\n"
            f"  指向误差   {q['pointing_error_deg']:.1f}° / 波束 {q['beam_width_deg']:.1f}°\n"
            f"  天线增益   {q['gain_db']:+.1f} dB（链路余量）\n"
            f"  链路回执   {q['uplink_note']}\n"
            f"  反作用轮   {q['wheel_rpm']:.0f} rpm"
            f"{'  [饱和]' if q['wheel_saturated'] else ''}\n"
            f"  安全模式   {'ON' if q['safe_mode'] else 'OFF'}\n"
            f"  三舱续活   P={'UP' if self.chain_status()['payload_bridge'] else 'DOWN'} "
            f"C={'UP' if self.chain_status()['comms_route'] else 'DOWN'} "
            f"A={'UP' if self.chain_status()['adcs_link'] else 'DOWN'}"
            f"{'  [级联隔离]' if self.chain_isolated else ''}\n"
            f"  最近动作   {self.last_action}\n"
            "----------------------------\n"
        )


class BusRegistry:
    """按 (队伍, 卫星) 保存三舱状态。"""

    def __init__(self) -> None:
        self._buses: dict[str, SatBus] = {}
        self._stage_hook = None

    def bind_stage_hook(self, hook) -> None:
        self._stage_hook = hook

    @staticmethod
    def _key(team_id: str | int, sat_id: str) -> str:
        return f"{team_id}|{sat_id}"

    def get(self, team_id: str | int, sat_id: str) -> SatBus:
        key = self._key(team_id, sat_id)
        bus = self._buses.get(key)
        if bus is None:
            item = challenges.info(sat_id) or {}
            bus = SatBus(int(team_id), sat_id, item.get("orbit", "leo"))
            self._buses[key] = bus
        return bus

    def reset(self, team_id: str | int, sat_id: str) -> SatBus:
        key = self._key(team_id, sat_id)
        bus = self.get(team_id, sat_id)
        bus.blue_recover("地面干预：姿控复位并轮换总线凭据")
        self._buses[key] = bus
        return bus

    def all_buses(self) -> list[SatBus]:
        return list(self._buses.values())

    def tick(self, dt: float) -> None:
        for bus in list(self._buses.values()):
            bus.tick(dt)

    def for_team(self, team_id: str | int) -> list[dict]:
        return [b.summary() for b in self._buses.values() if b.team_id == int(team_id)]

    def quality(self, team_id: str | int, sat_id: str) -> dict:
        return self.get(team_id, sat_id).quality()

    # ---------- 攻击链 ----------

    def mark_payload(self, team_id: str | int, sat_id: str) -> str:
        """载荷舱被打穿：泄漏通信舱凭据。只在第一次返回提示。"""
        bus = self.get(team_id, sat_id)
        bus.payload_owned = True
        if bus.payload_leak_sent:
            return ""
        bus.payload_leak_sent = True
        bus.last_action = "载荷舱被接管，星上总线凭据泄漏"
        return (
            "\n[BUS] 载荷内存中残留星上总线凭据：\n"
            f"      comms <- {bus.comms_token}\n"
        )

    def _award(self, bus: SatBus, stage: str) -> None:
        def once(name: str) -> None:
            if name in bus.awarded_stages or not self._stage_hook:
                return
            bus.awarded_stages.add(name)
            self._stage_hook(bus.team_id, bus.sat_id, name, STAGE_POINTS[name])

        if stage == "comms" and not bus.comms_stage:
            bus.comms_stage = True
            once("comms")
        if stage == "adcs" and not bus.adcs_stage:
            bus.adcs_stage = True
            once("adcs")
        # 组合分只在三舱同一时刻都在线时结算一次。被蓝军轮换凭据后重新打通
        # 也不会再给一次（DB 主键去重 + 本对象一次性标记）。
        if not bus.sync_awarded and bus.chain_status()["coordinated"]:
            bus.sync_awarded = True
            if self._stage_hook:
                self._stage_hook(bus.team_id, bus.sat_id, "sync", STAGE_POINTS["sync"])


REGISTRY = BusRegistry()


# ---------- 命令解析 ----------

def _fmt_signed(value: int) -> int:
    return value if value < 0x80 else value - 0x100


def handle_command(team_id: str | int, sat_id: str, cmd: str, ctx: dict | None = None) -> str | None:
    """处理 BUS 前缀的星上总线命令。不是 BUS 命令时返回 None。"""
    text = cmd.strip()
    if not text.upper().startswith("BUS"):
        return None
    bus = REGISTRY.get(team_id, sat_id)
    ctx = ctx or {}
    parts = text.split()
    sub = [p.upper() for p in parts[1:]]

    if not sub:
        return bus.overview_text()

    if sub[0] == "HELP":
        return (
            "BUS                       三舱总览\n"
            "BUS LOGIN comms <凭据>    登录通信舱\n"
            "BUS LOGIN adcs <口令>     登录姿控舱\n"
            "BUS COMMS STATUS|NEIGHBORS|KEYS|DIAG\n"
            "BUS ADCS STATUS|PARAM <k> <v>|WHEEL|SAFE on|off|RESET\n"
            "链路回执与三舱续活(P→C→A)随每次 STATUS/PARAM 回显；\n"
            "协同接管分只在三舱同时在线时结算一次。\n"
        )

    if sub[0] == "LOGIN":
        if len(parts) < 4:
            return "BUS LOGIN 用法：BUS LOGIN <comms|adcs> <token>"
        module = sub[1]
        supplied = parts[3].strip()
        if module == "COMMS":
            if not bus.payload_owned:
                return "总线拒绝：会话来源未授权。"
            if bus.chain_isolated:
                return "总线拒绝：载荷桥已下线，通信舱会话级联隔离。"
            if supplied != bus.comms_token:
                return "总线拒绝：通信舱凭据无效。"
            bus.comms_auth = True
            bus.last_action = "通信舱被登录"
            REGISTRY._award(bus, "comms")
            return (
                "==== COMMS MODULE / 通信舱 ====\n"
                f"  星间邻居表与转发度量已解锁（{len(ctx.get('route') or [])} 跳在途）\n"
                "  STATUS    本舱状态与邻居\n"
                "  NEIGHBORS 当前 ISL 邻居\n"
                "  KEYS      链路密钥与转发度量\n"
                "  DIAG      维护诊断\n"
            )
        if module == "ADCS":
            if not bus.comms_auth:
                return "总线拒绝：会话来源未授权。"
            if bus.chain_isolated:
                return "总线拒绝：星间路由已下线，姿控舱会话级联隔离。"
            if supplied != bus.adcs_token:
                return "总线拒绝：姿控口令无效。"
            bus.adcs_auth = True
            bus.last_action = "姿控舱被登录"
            REGISTRY._award(bus, "adcs")
            return (
                "==== ADCS MODULE / 姿控舱 ====\n"
                f"  当前姿态 {bus.state} | 指向误差 {bus.pointing_error_deg:.1f}°\n"
                "  STATUS                 姿态与轮组遥测\n"
                "  PARAM <k> <v>          写控制常数（kp / bias / safe）\n"
                "  WHEEL                  反作用轮状态\n"
                "  SAFE on|off            安全模式\n"
                "  RESET                  复位姿态（需仍能连上）\n"
            )
        return "总线拒绝：未知分系统。"

    if sub[0] == "COMMS":
        if not bus.comms_auth:
            return "通信舱未登录：BUS LOGIN comms <凭据>"
        if bus.chain_isolated or not bus.payload_owned:
            return "通信舱级联隔离：载荷桥心跳丢失，下游会话挂起，等待星务复位。"
        action = sub[1] if len(sub) > 1 else "STATUS"
        q = bus.quality()
        if action == "STATUS":
            return (
                f"COMMS {bus.sat_id} | ISL 转发 {ctx.get('route_hops', 0)} 跳 | "
                f"单程 {float(ctx.get('total_one_way_ms', 0)):.1f} ms\n"
                f"  链路密钥  K-{bus.comms_token[-6:]}\n"
                f"  转发度量  {'已篡改' if bus.pointing_error_deg > 6 else '正常'}\n"
                f"  载荷桥    {'UP' if bus.chain_status()['payload_bridge'] else 'DOWN'}\n"
                f"  链路回执  {q['uplink_note']}\n"
                f"  邻星      {', '.join((ctx.get('route') or [])[1:]) or '当前无在途路由'}"
            )
        if action == "NEIGHBORS":
            path = ctx.get("route") or []
            if len(path) < 2:
                return "当前没有已建立的星间路由，邻居表为空。"
            return "ISL 邻居：" + ", ".join(path[1:])
        if action == "KEYS":
            return (
                f"ISL LINK KEYS ({bus.sat_id})\n"
                f"  uplink   K-{bus.comms_token[-6:]}  AES-256\n"
                f"  crosslink K-{bus.adcs_token[-6:]}  只读"
            )
        if action == "DIAG":
            return (
                f"DIAG {bus.sat_id}\n"
                f"  payload bridge : {'up' if bus.chain_status()['payload_bridge'] else 'down'}\n"
                f"  comms bus      : {'up' if bus.chain_status()['comms_route'] else 'down'}\n"
                f"  adcs service   : {'up' if bus.chain_status()['adcs_link'] else 'down'}\n"
                f"  uplink         : {q['uplink_note']}\n"
                f"  adcs password  : {bus.adcs_token}"
            )
        return f"通信舱未知命令：{' '.join(parts[1:])}"

    if sub[0] == "ADCS":
        if not bus.adcs_auth:
            return "姿控舱未登录：BUS LOGIN adcs <口令>"
        # 上游依赖是实时的：comms 路由或载荷桥掉了，写参数就上不去。
        chain = bus.chain_status()
        if not chain["adcs_link"]:
            why = "载荷桥心跳丢失" if not chain["payload_bridge"] else "星间路由已下线"
            return f"姿控指令被拒：{why}，全链已级联隔离。"
        action = sub[1] if len(sub) > 1 else "STATUS"
        if action == "STATUS":
            q = bus.quality()
            return (
                f"ADCS {bus.sat_id} | state={q['attitude_state']}\n"
                f"  pointing_error = {q['pointing_error_deg']:.2f} deg\n"
                f"  antenna_gain   = {q['gain_db']:+.2f} dB\n"
                f"  wheel          = {q['wheel_rpm']:.0f} rpm"
                f"{' [SATURATED]' if q['wheel_saturated'] else ''}\n"
                f"  uplink         = {q['uplink_note']}\n"
                f"  chain          = P{'↑' if chain['payload_bridge'] else '↓'} "
                f"C{'↑' if chain['comms_route'] else '↓'} A{'↑' if chain['adcs_link'] else '↓'}"
                f"  {'COORDINATED' if chain['coordinated'] else 'NOT COORDINATED'}\n"
                f"  kp={bus.kp:g}  bias={bus.bias_deg:g}deg  safe={'ON' if bus.safe_mode else 'OFF'}"
            )
        if action == "PARAM":
            if len(parts) < 5:
                return "PARAM 用法：BUS ADCS PARAM <kp|bias|safe> <value>"
            key = sub[2]
            raw = parts[4]
            if key == "KP":
                try:
                    value = float(raw)
                except ValueError:
                    return "PARAM 拒绝：kp 必须是数值"
                bus.kp = value
                if value > 12.0 or value < 0.05:
                    bus.last_action = f"姿控增益 kp={value:g} 写入后回路发散"
                    return (f"PARAM kp={value:g} 已写入。\n"
                            "控制器自检：回路发散。\n"
                            f"  {bus.quality()['uplink_note']}")
                bus.last_action = f"姿控增益 kp={value:g}"
                return (f"PARAM kp={value:g} 已写入。控制器自检：稳定。\n"
                        f"  {bus.quality()['uplink_note']}")
            if key == "BIAS":
                try:
                    value = float(raw)
                except ValueError:
                    return "PARAM 拒绝：bias 必须是角度值"
                bus.bias_deg = value
                bus.last_action = f"姿态偏置 bias={value:g} deg"
                return (f"PARAM bias={value:g}deg 已写入。\n"
                        f"  {bus.quality()['uplink_note']}")
            if key == "SAFE":
                state = raw.upper() in ("ON", "1", "TRUE", "YES")
                bus.safe_mode = state
                bus.last_action = f"安全模式 {'开启' if state else '关闭'}"
                return f"安全模式 {'ON' if state else 'OFF'}。"
            return "PARAM 拒绝：只接受 kp / bias / safe"
        if action == "WHEEL":
            return (f"REACTION WHEEL {bus.wheel_rpm:.0f} rpm"
                    f"{' [SATURATED]' if bus.wheel_saturated else ''} | "
                    f"limit {WHEEL_SATURATED_RPM:.0f} rpm")
        if action == "SAFE":
            if len(parts) < 4:
                return "SAFE 用法：BUS ADCS SAFE on|off"
            state = sub[2] in ("ON", "1", "TRUE")
            bus.safe_mode = state
            return f"安全模式 {'ON' if state else 'OFF'}。"
        if action == "RESET":
            if bus.state == "LOST":
                return "复位失败：星地链路已中断，指令上不去。只能等星务安全模式超时。"
            bus._recover("姿控舱本地复位")
            return "姿态已复位：指向误差归零，轮组回到额定转速。"
        return f"姿控舱未知命令：{' '.join(parts[1:])}"

    return "总线未知命令，输入 BUS HELP 查看。"
