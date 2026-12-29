import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
FLAGS_DIR = ROOT / "flags"
DB_PATH = ROOT / "data" / "range.db"
STATIC_DIR = ROOT / "static"

# 地面站：西安
GS_LAT_DEG = 34.3416
GS_LON_DEG = 108.9398

# 地面站：全球分布 6 个站。西安 GS-01 是红方自己的入口站（不需要攻击，
# 开局即控，它当前直视的卫星就是第一批可攻击目标）；GS-02..GS-06 是敌方站，
# 各有站控蓝军（IDS/封禁），开局全部可见、可攻击，攻破后解锁该站直视的卫星。
# 注意：GS_LAT_DEG/GS_LON_DEG 仍被轨道引擎当作"默认主场"（西安），保留兼容。
PRIMARY_GS = "GS-01"
GROUND_STATIONS = (
    {"id": "GS-01", "name": "西安", "label": "XI'AN", "lat_deg": 34.3416,
     "lon_deg": 108.9398, "primary": True, "region": "CN",
     "alt_m": 400, "antenna_m": 13.0, "antennas": 3, "bands": "S/X/Ka",
     "role": "红方主控入口站"},
    {"id": "GS-02", "name": "斯瓦尔巴", "label": "SVALBARD", "lat_deg": 78.2297,
     "lon_deg": 15.4075, "primary": False, "region": "NO",
     "alt_m": 450, "antenna_m": 12.0, "antennas": 2, "bands": "S/X",
     "role": "极区测控站"},
    {"id": "GS-03", "name": "马德里", "label": "MADRID", "lat_deg": 40.4168,
     "lon_deg": -3.7038, "primary": False, "region": "ES",
     "alt_m": 660, "antenna_m": 15.0, "antennas": 3, "bands": "S/X/Ka",
     "role": "欧洲测控站"},
    {"id": "GS-04", "name": "哈特比斯特胡克", "label": "HARTEBEESTHOEK",
     "lat_deg": -25.8885, "lon_deg": 27.6883, "primary": False, "region": "ZA",
     "alt_m": 1400, "antenna_m": 12.0, "antennas": 2, "bands": "S/X",
     "role": "非洲测控站"},
    {"id": "GS-05", "name": "堪培拉", "label": "CANBERRA", "lat_deg": -35.4014,
     "lon_deg": 148.9817, "primary": False, "region": "AU",
     "alt_m": 700, "antenna_m": 13.0, "antennas": 3, "bands": "S/X/Ka",
     "role": "澳洲测控站"},
    {"id": "GS-06", "name": "库鲁", "label": "KOUROU", "lat_deg": 5.1611,
     "lon_deg": -52.6493, "primary": False, "region": "GF",
     "alt_m": 50, "antenna_m": 15.0, "antennas": 2, "bands": "S/X",
     "role": "赤道发射场测控站"},
)
GS_ALT_KM = 0.4

# 硬件接口星：LEO / MEO / GEO 各留一颗，作为后续飞腾派替换后端的占位。
# 虚拟端它们仍是普通 CTF 题；硬件接入时只换题目后端，不动上层 UI 与判分。
HARDWARE_INTERFACE_SATS = ("L02-05", "M02-02", "G05")

# 虚拟端第一版只上 8 道精品题（6~8 颗），其余卫星保留为轨道中继节点，
# 没有 flag、不可被"占领"，只参与可见性、ISL 路由与探测拓扑。
# 选择这 8 颗的方式：它们彼此通过 ISL 连成可逐跳推进的链路，
# 且西安/斯瓦尔巴/马德里/哈特比斯特胡克/堪培拉/库鲁都能看到至少一颗。
#   L02-01(通信) → L02-05(姿控/接口) → L02-04(载荷) → L01-04(载荷)
#   G01(导航) → M02-02(姿控/接口)；G05 为真实主机 ground-ops(接口)
# 指定每颗星的实际题型（覆盖 family_cycle，保证 6 个题型都覆盖到）。
CHALLENGE_SATELLITES: dict[str, str] = {
    "L01-04": "isl-route",
    "L02-01": "ground-station",
    "L02-04": "ccsds-overflow",
    "L02-05": "nav-spoof",
    "M01-01": "weak-prng",
    "M02-02": "ground-station",
    "G01": "nav-spoof",
    "G05": "ground-ops",
}
CHALLENGE_SATELLITE_IDS = tuple(CHALLENGE_SATELLITES)

# 真题 → 物理节点绑定（按题目类型归位，不划分星上舱位；舱位留给硬件端）。
#   * 新兵营 3 题放 GEO：对西安恒定可见，不用死等过境窗口；
#   * 地面段 5 题对应 5 个敌方地面站 GS-02..GS-06（开局全部可攻击）；
#   * 重分析/长会话题放 GEO + MEO（可见窗口长），短平快交互题放 LEO；
#   * 27 颗卫星各有一道 2020 题；HaaS 2022 的 3 道难题挂到新增的 GEO 中继节点
#     G08/G09/G10（不与 2020 题共用卫星）：编码服务(black_hole)→G08，
#     星间路由(dijkstar)→G09，对日指向(sunfun)→G10。
HAS_NODE_MAP: dict[str, str] = {
    # 新兵训练营 → GEO 恒定可见
    "basic-file": "G01",
    "basic-service": "G02",
    "basic-handoff": "G03",
    # 地面段 → 敌方地面站（全部开局可打，不按顺序）
    "antenna": "GS-02",
    "verizon": "GS-03",
    "goose": "GS-04",
    "rbs_m2": "GS-05",
    "vaxthesat": "GS-06",
    # 长会话 / 重分析 → GEO（G06/G07）+ MEO（可见窗口长）
    "monroe": "G06",
    "nena": "G07",
    "jackson": "G04",
    "mission": "G05",
    "beckley": "M01-01",
    "attitude": "M01-02",
    "centroids": "M01-03",
    "filter": "M01-04",
    "spacebook": "M01-05",
    "myspace": "M02-01",
    "major_tom": "M02-02",
    "chagford": "M02-03",
    "sparc2": "M02-04",
    "rogue": "M02-05",
    # 短平快交互题 → LEO（10 颗）
    "bus": "L01-01",
    "patch": "L01-02",
    "sparc1": "L01-03",
    "phasor": "L01-04",
    "phasor2": "L01-05",
    "modem": "L02-01",
    "leaky": "L02-02",
    "rfmagic": "L02-03",
    "tweet": "L02-04",
    "apollo_gcm": "L02-05",
    # HaaS 2022 真题：挂在新增的 GEO 中继节点，不与 2020 题共用卫星
    "black_hole": "G08",
    "dijkstar": "G09",
    "sunfun": "G10",
}
HAS_GROUND_SLUGS = tuple(s for s, n in HAS_NODE_MAP.items() if n.startswith("GS-"))

# 攻防门控：只有已攻破的地面站 / 已打穿的卫星才允许访问下一跳。
# 老回归测试可在本地用 RANGE_ACCESS_GATE=0 关掉（不影响线上默认行为）。
ACCESS_GATE_ENABLED = os.environ.get("RANGE_ACCESS_GATE", "1") == "1"
GS_CHALLENGE_POINTS = 100

# 最低可用仰角。具体值由各轨道定义覆盖。
MIN_ELEV_DEG = 10.0

# 星间链路最多允许的中继跳数。这是"接触窗口"的物理来源：
# 目标星即使在网络里，只要距接入星超过 N 跳，当前构型下就不可达，
# 必须等它随轨道运动进入接入星附近（下一接触窗口）才能访问。
MAX_ISL_HOPS = int(os.environ.get("RANGE_MAX_ISL_HOPS", "5"))

# 跨轨道星间链路：LEO↔MEO、MEO↔GEO 各有若干条激光中继，
# 让三层轨道在态势图上是一个连通的混合网络，而不是三张互不相干的图。
CROSS_ORBIT_MAX_RANGE_KM = float(os.environ.get("RANGE_CROSS_ORBIT_RANGE", "60000"))
CROSS_ORBIT_LINKS_PER_BOUNDARY = int(os.environ.get("RANGE_CROSS_ORBIT_LINKS", "3"))

# 探针一次能沿着 ISL 回传几跳的邻居身份
PROBE_BFS_HOPS = int(os.environ.get("RANGE_PROBE_HOPS", "3"))

# 接触窗口闸门总开关。关掉可复现旧版行为，便于回归测试。
CONTACT_GATE_ENABLED = os.environ.get("RANGE_CONTACT_GATE", "1") == "1"

# S 波段上行频率，用于多普勒解算
UPLINK_FREQ_HZ = 2.2e9

# 仿真时间加速倍率。教学演示可设为 5，让一次 LEO 过境在约一分半内完成。
SIM_SPEED = float(os.environ.get("RANGE_SIM_SPEED", "1"))

# 固定仿真起始时刻（ISO 8601）。用于可复现的演示与测试。
SIM_START_ISO = os.environ.get("RANGE_SIM_START_ISO", "")

# 蓝军内核：星务自主故障检测与恢复。
# off/observe 只做检测记录；active 在响应窗口内遏制并复位；hard 缩短窗口。
BLUE_MODE = os.environ.get("RANGE_BLUE_MODE", "active").lower()
BLUE_CONTAIN_SEC = float(os.environ.get("RANGE_BLUE_CONTAIN_SEC", "16"))
BLUE_RECOVER_SEC = float(os.environ.get("RANGE_BLUE_RECOVER_SEC", "60"))
if BLUE_MODE == "hard":
    BLUE_CONTAIN_SEC = float(os.environ.get("RANGE_BLUE_HARD_CONTAIN_SEC", "8"))
    BLUE_RECOVER_SEC = float(os.environ.get("RANGE_BLUE_HARD_RECOVER_SEC", "16"))

# 地面站蓝军（站控 IDS）：只配在敌方地面站（GS-02..GS-06），卫星不配。
# 复用蓝军协议语义（NOMINAL/WATCH/ALERT + 检测/遏制/恢复 + 事件审计）：
#   * WATCH 只进审计，不打断会话；
#   * ALERT 立即阻断当前请求，经过 CONTAIN_SEC 后封禁控制台 LOCK_SEC 秒，到期自动恢复。
# 留活口：IDS 只对 TRACK 的 az/el 位置参数做元字符扫描，operator 字段仅异步审计（WATCH）。
GS_BLUE_MODE = os.environ.get("RANGE_GS_BLUE_MODE", "active").lower()
GS_BLUE_CONTAIN_SEC = float(os.environ.get("RANGE_GS_BLUE_CONTAIN_SEC", "4"))
GS_BLUE_LOCK_SEC = float(os.environ.get("RANGE_GS_BLUE_LOCK_SEC", "12"))

# 交付形态：同一套仿真内核的两种产品形态，切换只靠环境变量。
# ctf   = 公开免费版，只保留侦察/解题/判分；不跑占领与蓝军，也不暴露教师端。
# range = 授权专业版，打开占领状态机、蓝军 FDIR 与教师端（默认，保证既有演示不变）。
EDITION = os.environ.get("RANGE_EDITION", "range").strip().lower()
if EDITION not in ("ctf", "range"):
    EDITION = "range"

EDITION_FEATURES: dict[str, dict] = {
    "ctf": {
        "label": "CTF 公开版",
        "capture": False,
        "blue": False,
        "teacher": False,
    },
    "range": {
        "label": "演练专业版",
        "capture": True,
        "blue": True,
        "teacher": True,
    },
}


def edition_feature(name: str) -> bool:
    """某个能力在当前交付形态下是否开放。"""
    return bool(EDITION_FEATURES[EDITION].get(name, False))


SPEED_OF_LIGHT_KM_S = 299792.458
EARTH_RADIUS_KM = 6378.137
EARTH_MU_KM3_S2 = 398600.4418
EARTH_ROTATION_RAD_S = 7.2921150e-5

# 每队伍的链路代理起始端口
PROXY_PORT_BASE = 19000
# 可用端口数量。必须与云服务器防火墙实际放行的范围一致，
# 否则建队成功但选手连不上（腾讯云轻量默认只开了 19000-19020）。
PROXY_PORT_LIMIT = int(os.environ.get("RANGE_PROXY_PORT_LIMIT", "21"))

# 演示页面展示的公网地址，部署时可覆盖
SERVER_PUBLIC_HOST = os.environ.get("RANGE_PUBLIC_HOST", "127.0.0.1")
TARGET_HOST = "127.0.0.1"

# 五类载荷靶标服务端口。每一类服务承载多颗卫星的独立题目实例。
TARGET_PORTS = {
    "ground-station": 17001,
    "ccsds-overflow": 17002,
    "weak-prng": 17003,
    "nav-spoof": 17004,
    "isl-route": 17005,
    # 地面站控制台（天线/跟踪/遥测）：所有 GS 共用一个行式引擎端口，
    # 由 handshake 里的 CHALLENGE GS-xx 区分站点与 flag。
    "ground-console": 17006,
}

# 真实靶机后端：不再走 Python 模拟引擎，而是直接透传到一台真实主机。
# 容器只挂在内部 bridge 上（--internal，容器不可出网），只有宿主机能连，
# 因此公网无法绕过卫星链路直连靶机。
EXTERNAL_TARGETS = {
    "ground-ops": {
        "host": os.environ.get("RANGE_OPS_HOST", "172.31.0.11"),
        "port": int(os.environ.get("RANGE_OPS_PORT", "22")),
    },
}

# 真实靶机题的 flag 必须与容器内文件一致，因此不按队伍动态生成。
OPS_FLAG = os.environ.get("RANGE_OPS_FLAG", "SATCTF{0ps_console_bootstrap_2026}")

# 链路代理参数
BANDWIDTH_BYTES_PER_SEC = 8192
CHUNK_SIZE = 1024

# 真实主机靶机是交互式会话，带宽不能按遥测口径卡（SSH 一次密钥交换要几 KB），
# 时延与误码仍然照常注入。
RAW_BANDWIDTH_BYTES_PER_SEC = 65536

# 链路层误码 → 重传。误码不破坏字节流（那会让 SSH 直接断、nc 出现乱码），
# 而是按 RTO 退避重传同一块：终端上表现为卡顿/吞吐下降；连续失败超过
# LINK_MAX_RETRIES 次才判定链路失步断开。
LINK_MAX_RETRIES = 4
LINK_RTO_BASE_SEC = 0.25
LINK_RTO_MAX_SEC = 3.0

# 动态 flag 签名密钥；默认值仅供本地离线演示，部署时必须通过 RANGE_FLAG_SECRET 覆盖
FLAG_SECRET = os.environ.get("RANGE_FLAG_SECRET", "m1-local-demo-secret-change-me")

# 默认展示轨道，可用 RANGE_ACTIVE_ORBIT 覆盖
DEFAULT_ORBIT = os.environ.get("RANGE_ACTIVE_ORBIT", "leo")

FAMILY_LABELS = {
    "ground-station": "GS-CMD",
    "ccsds-overflow": "CCSDS",
    "weak-prng": "AUTH",
    "nav-spoof": "NAV",
    "isl-route": "ISL",
    "ground-ops": "OPS",
    "ground-console": "GS-CTRL",
    "relay": "RELAY",
}

FAMILY_COLORS = {
    "ground-station": "#5dcaa5",
    "ccsds-overflow": "#ffd166",
    "weak-prng": "#7ab8ff",
    "nav-spoof": "#c792ea",
    "isl-route": "#ff8f70",
    "ground-ops": "#3ad0e0",
    "ground-console": "#ffd166",
    "relay": "#5b7083",
}

# 轨道定义。LEO 用真实 TLE/SGP4；MEO 用解析圆轨道；GEO 用固定经度轨道。
# 三个轨道都拥有多颗卫星，且每颗卫星对应一个独立靶场题实例。
ORBIT_DEFS: dict[str, dict] = {
    "leo": {
        "label": "LEO · 低轨通信星座 2×5",
        "short": "LEO",
        "mode": "sgp4",
        "min_elev_deg": 10.0,
        "loss_floor": 0.02,
        "loss_slope": 0.10,
        "color": "#2f8f6b",
        "note": "真实 TLE 驱动，10 颗星 / 2 个轨道面，过境只有几分钟，LOS 后必须等待下一圈。",
        "constellation": {
            "planes": 2,
            "sats_per_plane": [5, 5],
            "raan_step_deg": 60.0,
            "family_cycle": ["ground-station", "ccsds-overflow", "weak-prng", "isl-route", "nav-spoof"],
            # 5 星一面的相位间隔 72°，相邻星弦长约 8100 km，
            # 因此激光链路距离上限 9500 km，环内依然连通。
            "isl_max_range_km": 9500.0,
            "isl_processing_ms": 0.35,
            "isl_loss_per_hop": 0.004,
        },
    },
    "meo": {
        "label": "MEO · 导航星座 2×5",
        "short": "MEO",
        "mode": "circular",
        "alt_km": 20200.0,
        "inclination_deg": 55.0,
        "raan_deg": 75.0,
        "phase_deg": 210.0,
        "epoch": "2026-11-23T00:00:00Z",
        "min_elev_deg": 5.0,
        "loss_floor": 0.01,
        "loss_slope": 0.05,
        "color": "#7a5cc4",
        "note": "典型导航星座高度，10 颗星分两轨道面，约 12 小时一圈，可见窗口长，传播时延明显高于 LEO。",
        "constellation": {
            "planes": 2,
            "sats_per_plane": [5, 5],
            "raan_step_deg": 90.0,
            "phase_step_deg": 72.0,
            "family_cycle": ["nav-spoof", "weak-prng", "isl-route", "ccsds-overflow", "ground-station"],
            "isl_max_range_km": 46000.0,
            "isl_processing_ms": 0.8,
            "isl_loss_per_hop": 0.002,
        },
    },
    "geo": {
        "label": "GEO · 中继星座 10 星",
        "short": "GEO",
        "mode": "fixed_longitude",
        "alt_km": 35786.0,
        "min_elev_deg": 5.0,
        "loss_floor": 0.005,
        "loss_slope": 0.02,
        "color": "#c47a1e",
        "note": "4 颗主经度中继星 + 6 颗附加中继星，对西安近乎恒定可见，单程传播时延约 120ms，与 LEO 的切换体验完全不同。",
        "constellation": {
            "longitudes_deg": [75.0, 105.0, 135.0, 165.0],
            "family_cycle": ["nav-spoof", "ground-station", "ccsds-overflow", "weak-prng"],
            # 第 5 颗是中继星下的地面段运维网关：题目后端是一台真实主机。
            # GEO 对西安恒定可见、时延稳定，适合需要长会话的渗透链；
            # LEO 一次过境只有几分钟，SSH 里连信息收集都做不完。
            "extra_sats": [
                {"id": "G05", "label": "RELAY-05", "lon_deg": 85.0, "family": "ground-ops"},
                {"id": "G06", "label": "RELAY-06", "lon_deg": 55.0, "family": "relay"},
                {"id": "G07", "label": "RELAY-07", "lon_deg": 145.0, "family": "relay"},
                # HaaS 2022 三道难题的专用节点：新增 GEO 星，不占用 2020 题卫星
                {"id": "G08", "label": "RELAY-08", "lon_deg": 65.0, "family": "relay"},
                {"id": "G09", "label": "RELAY-09", "lon_deg": 115.0, "family": "relay"},
                {"id": "G10", "label": "RELAY-10", "lon_deg": 175.0, "family": "relay"},
            ],
            "isl_max_range_km": 85000.0,
            "isl_processing_ms": 1.2,
            "isl_loss_per_hop": 0.001,
        },
    },
}

# 兼容旧配置引用
LEO_PLANES = ORBIT_DEFS["leo"]["constellation"]["planes"]
LEO_SATS_PER_PLANE = ORBIT_DEFS["leo"]["constellation"]["sats_per_plane"]
PAYLOAD_SLUGS = tuple(FAMILY_LABELS)
PAYLOAD_LABELS = FAMILY_LABELS
PAYLOAD_COLORS = FAMILY_COLORS
ISL_MAX_RANGE_KM = ORBIT_DEFS["leo"]["constellation"]["isl_max_range_km"]
ISL_HOP_PROCESSING_MS = ORBIT_DEFS["leo"]["constellation"]["isl_processing_ms"]
ISL_LOSS_PER_HOP = ORBIT_DEFS["leo"]["constellation"]["isl_loss_per_hop"]


def _family_for(key: str, plane: int, slot: int, index: int) -> str:
    c = ORBIT_DEFS[key]["constellation"]
    cycle = c.get("family_cycle") or c.get("family_by_plane") or []
    if not cycle:
        return "ground-station"
    return cycle[index % len(cycle)]


def _plane_sizes(c: dict) -> list[int]:
    raw = c["sats_per_plane"]
    if isinstance(raw, (list, tuple)):
        return [int(n) for n in raw]
    return [int(raw)] * int(c["planes"])


def build_constellation(key: str) -> list[dict]:
    """构建指定轨道的多星清单。每颗星有一个独立 challenge slug。"""
    definition = ORBIT_DEFS[key]
    c = definition["constellation"]
    specs: list[dict] = []

    if definition["mode"] == "sgp4":
        sizes = _plane_sizes(c)
        index = 0
        for plane, count in enumerate(sizes):
            for slot in range(count):
                family = _family_for(key, plane, slot, index)
                specs.append({
                    "id": f"L{plane + 1:02d}-{slot + 1:02d}",
                    "label": f"P{plane + 1}-S{slot + 1}",
                    "plane": plane,
                    "slot": slot,
                    "raan_offset_deg": plane * float(c.get("raan_step_deg", 360.0 / c["planes"])),
                    "ma_offset_deg": slot * (360.0 / count),
                    "family": family,
                    "payload": family,
                    "payload_label": FAMILY_LABELS[family],
                    "color": FAMILY_COLORS[family],
                })
                index += 1
    elif definition["mode"] == "circular":
        sizes = _plane_sizes(c)
        index = 0
        for plane, count in enumerate(sizes):
            for slot in range(count):
                family = _family_for(key, plane, slot, index)
                specs.append({
                    "id": f"M{plane + 1:02d}-{slot + 1:02d}",
                    "label": f"MP{plane + 1}-S{slot + 1}",
                    "plane": plane,
                    "slot": slot,
                    "raan_offset_deg": plane * c["raan_step_deg"],
                    "ma_offset_deg": slot * c["phase_step_deg"] + plane * c["phase_step_deg"] / 2.0,
                    "family": family,
                    "payload": family,
                    "payload_label": FAMILY_LABELS[family],
                    "color": FAMILY_COLORS[family],
                })
                index += 1
    elif definition["mode"] == "fixed_longitude":
        for slot, lon in enumerate(c["longitudes_deg"]):
            family = _family_for(key, 0, slot, slot)
            specs.append({
                "id": f"G{slot + 1:02d}",
                "label": f"RELAY-{slot + 1:02d}",
                "plane": 0,
                "slot": slot,
                "lon_deg": lon,
                "family": family,
                "payload": family,
                "payload_label": FAMILY_LABELS[family],
                "color": FAMILY_COLORS[family],
            })
        for extra in c.get("extra_sats", []):
            family = extra["family"]
            specs.append({
                "id": extra["id"],
                "label": extra["label"],
                "plane": 0,
                "slot": len(specs),
                "lon_deg": extra["lon_deg"],
                "family": family,
                "payload": family,
                "payload_label": FAMILY_LABELS[family],
                "color": FAMILY_COLORS[family],
            })
    else:
        raise ValueError(f"unsupported orbit mode: {definition['mode']}")

    # 最终裁定：只有 CHALLENGE_SATELLITES 里的 8 颗是题目星，其余全是中继。
    for spec in specs:
        fam = CHALLENGE_SATELLITES.get(spec["id"], "relay")
        spec["family"] = fam
        spec["payload"] = fam
        spec["payload_label"] = FAMILY_LABELS[fam]
        spec["color"] = FAMILY_COLORS[fam]
        spec["is_challenge"] = fam != "relay"
        spec["role"] = "challenge" if fam != "relay" else "relay"
    return specs


CONSTELLATIONS: dict[str, list[dict]] = {
    key: build_constellation(key) for key in ORBIT_DEFS
}

LEO_CONSTELLATION = CONSTELLATIONS["leo"]


def build_isl_edges(key: str) -> list[dict]:
    """面内环形链路 + 相邻面同相位跨面链路。"""
    specs = CONSTELLATIONS[key]
    by_plane: dict[int, list[dict]] = {}
    for s in specs:
        by_plane.setdefault(s["plane"], []).append(s)
    planes = [by_plane[p] for p in sorted(by_plane)]
    edges: list[dict] = []
    for group in planes:
        for i, a in enumerate(group):
            b = group[(i + 1) % len(group)]
            edges.append({"a": a["id"], "b": b["id"], "kind": "intra"})
    for i in range(len(planes) - 1):
        for a, b in zip(planes[i], planes[i + 1]):
            edges.append({"a": a["id"], "b": b["id"], "kind": "inter"})
    # LEO 四面包成环；MEO 两面之间已有跨面链路，不再重复连接首尾。
    if len(planes) > 2:
        for a, b in zip(planes[-1], planes[0]):
            edges.append({"a": a["id"], "b": b["id"], "kind": "inter"})
    return edges


ISL_EDGES: dict[str, list[dict]] = {
    key: build_isl_edges(key) for key in ORBIT_DEFS
}

# 每类载荷的默认入口星（只在 8 颗题目星里取，中继星不算题目）。
DEFAULT_CHALLENGE_BY_FAMILY: dict[str, str] = {}
for _key, _specs in CONSTELLATIONS.items():
    for _s in _specs:
        if _s.get("is_challenge", True):
            DEFAULT_CHALLENGE_BY_FAMILY.setdefault(_s["family"], _s["id"])

LEGACY_SLUG_TO_FAMILY = {
    "ground-station": "ground-station",
    "ccsds-overflow": "ccsds-overflow",
    "weak-prng": "weak-prng",
    "nav-spoof": "nav-spoof",
    "isl-route": "isl-route",
    "ground-ops": "ground-ops",
}

# 切换滞回：当前服务星仍可见、且没有明显更优候选时不切换，避免仰角抖动导致乒乓。
HANDOVER_HYSTERESIS_DEG = 6.0
HANDOVER_MIN_DWELL_SEC = 45.0

# 过境切换后，靶标会话检查点的保留时间（真实秒）。
CHECKPOINT_TTL_SEC = 1800
