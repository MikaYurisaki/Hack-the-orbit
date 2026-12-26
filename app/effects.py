"""攻破效果：把"拿到 flag"落成目标节点上真实可见的物理变化。

不新增计分、不新增状态机，只写既有 SatBus 字段：
  - 姿控/轨道/任务规划类题 -> 姿控基准被改写（偏置 3.2°）
  - 通信/信号/射频类题     -> 波束指向偏置（2.6°）
  - 载荷/其它类题         -> 观测基准偏置（2.2°）
偏置落在波束宽度以内、吃不满链路余量：
  * /api/universe 的 node.attitude 立即出现 pointing_error / gain / degraded；
  * has_map 的节点附带 effect；
  * 蓝军只把它判成 WATCH（审计），不会在 60s 看门狗里自动复位抹掉。
全部效果按 (队伍, 节点) 落在该队自己的 SatBus 上，不影响别队。
"""
from __future__ import annotations

from . import bus as satbus
from . import config

CONTROL_SLUGS = {
    "attitude", "filter", "sunfun", "mission", "beckley", "jackson", "rogue",
    "monroe", "bus", "patch", "sparc1", "sparc2", "solar",
}
COMMS_SLUGS = {
    "phasor", "phasor2", "major_tom", "modem", "nena", "rfmagic",
    "goose", "verizon", "vaxthesat", "leaky", "chagford", "dijkstar",
}
EFFECT_BIAS_DEG = {"control": 3.2, "comms": 2.6, "payload": 2.2}

# 偏置用途说明（写进事件的 detail，便于老师端核对）
EFFECT_NOTE = {
    "control": "姿控基准被改写，指向偏出标称锥",
    "comms": "波束指向偏置，下行增益下降",
    "payload": "观测基准偏置，链路余量下降",
}


def classify(slug: str) -> str:
    if slug in CONTROL_SLUGS:
        return "control"
    if slug in COMMS_SLUGS:
        return "comms"
    return "payload"


def apply(team_id: int | str, slug: str, node: str) -> dict | None:
    """在目标节点上施加一次可见的攻破后果（幂等）。"""
    if not node or node.startswith("GS-"):
        return None  # 地面站走 gs_progress 的站控/链路动画，不写星上总线
    if config.HAS_NODE_MAP.get(slug) not in (None, node):
        return None
    kind = classify(slug)
    bias = EFFECT_BIAS_DEG[kind]
    bus = satbus.REGISTRY.get(team_id, node)
    # 已经被蓝军复位（bias 归零）或首次攻破时写入；同一队重复提交不叠加。
    if abs(bus.bias_deg) < 0.01:
        bus.bias_deg = bias
        bus.last_action = f"节点被攻破（{slug}）：{EFFECT_NOTE[kind]}"
    return {
        "slug": slug, "node": node, "kind": kind,
        "bias_deg": round(abs(bus.bias_deg), 2),
        "action": bus.last_action,
    }


def summary(team_id: int | str, node: str) -> dict:
    """给 /api/has/nodes 节点条目附带的实时链路/姿态后果。"""
    q = satbus.REGISTRY.quality(team_id, node)
    return {
        "degraded": bool(q.get("degraded")),
        "attitude_state": q.get("attitude_state"),
        "pointing_error_deg": q.get("pointing_error_deg"),
        "link_margin_db": q.get("link_margin_db"),
        "uplink_note": q.get("uplink_note"),
    }
