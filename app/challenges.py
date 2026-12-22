"""星-题注册表：每颗卫星一个独立靶场题实例。

五类漏洞引擎（family）复用同一套靶标服务实现，但每颗卫星拥有独立的
challenge slug、动态 flag、会话检查点和判分记录。这样切题不是
"换一个字符串"，而是真的把链路目标星、ISL 路由和靶标实例一起换掉。

title / summary / label 只供教师端导出与内部编目，**不进任何选手可见接口**：
选手看到的只有卫星编号、轨道和遥测，载荷类型与漏洞形态必须自己去探测。
"""

from __future__ import annotations

from . import config

FAMILY_DEFS: dict[str, dict] = {
    "ground-station": {
        "label": "GS-CMD",
        "title": "地面站命令注入与明文遥测",
        "port": config.TARGET_PORTS["ground-station"],
        "summary": "星地诊断口把用户输入拼进维护命令，且遥测明文回传。利用 EXEC 拼接读取本星载荷文件。",
    },
    "ccsds-overflow": {
        "label": "CCSDS",
        "title": "CCSDS 帧长度有符号解析溢出",
        "port": config.TARGET_PORTS["ccsds-overflow"],
        "summary": "星载 TC 处理器把 CCSDS 无符号长度字段解析成 signed short，负长度触发相邻缓冲区回显。",
    },
    "weak-prng": {
        "label": "AUTH",
        "title": "星载认证弱 PRNG 令牌预测",
        "port": config.TARGET_PORTS["weak-prng"],
        "summary": "32 位 LCG 只下发高 16 位令牌。由两个连续输出穷举低位恢复状态，预测下一次令牌。",
    },
    "nav-spoof": {
        "label": "NAV",
        "title": "导航电文弱校验与序列预测",
        "port": config.TARGET_PORTS["nav-spoof"],
        "summary": "导航星广播电文使用固定步进序列与 8 位 XOR 校验。伪造下一帧序列号与校验值即可注入载荷。",
    },
    "isl-route": {
        "label": "ISL",
        "title": "星间路由度量符号注入",
        "port": config.TARGET_PORTS["isl-route"],
        "summary": "星载路由表把 8 位链路度量解析成有符号值。注入负度量制造负环，触发路由表越界回显。",
    },
    # 真实主机靶机：后端不是协议模拟器，而是一台跑着 sshd 的容器。
    # 客户端看到的是标准 OpenSSH，攻击面也从"发命令"变成"真的登录、真的提权"。
    "ground-ops": {
        "label": "OPS",
        "title": "地面段运维内网 · 真实主机渗透",
        "port": config.EXTERNAL_TARGETS["ground-ops"]["port"],
        "backend": "tcp",
        "summary": "中继星下挂的地面段运维主机。SSH 弱口令可登录，站内 satctl 被配了 sudo 免密，"
                   "而它把参数直接拼进 shell 命令。整条链路只有卫星在视时才通。",
        "access": {
            "protocol": "ssh",
            "user": "gs-ops",
            "note": "ssh 客户端需加 -o StrictHostKeyChecking=no；链路时延会让输入明显滞后",
        },
    },
}

ORBIT_ORDER = ("leo", "meo", "geo")


def _build_registry() -> tuple[dict[str, dict], list[dict]]:
    registry: dict[str, dict] = {}
    ordered: list[dict] = []
    for orbit in ORBIT_ORDER:
        for spec in config.CONSTELLATIONS[orbit]:
            # 中继卫星只保留轨道与 ISL 拓扑，不挂题目、不可被占领。
            if spec.get("role") == "relay":
                continue
            family = spec["family"]
            definition = FAMILY_DEFS[family]
            slug = spec["id"]
            item = {
                "slug": slug,
                "id": len(ordered) + 1,
                "orbit": orbit,
                "orbit_short": config.ORBIT_DEFS[orbit]["short"],
                "satellite_id": slug,
                "satellite_label": spec["label"],
                "family": family,
                "family_label": definition["label"],
                "color": spec["color"],
                "port": definition["port"],
                "backend": definition.get("backend", "engine"),
                "access": dict(definition.get("access", {})),
                "title": f"{spec['id']} · {definition['title']}",
                "summary": definition["summary"],
            }
            registry[slug] = item
            ordered.append(item)
    # 8 颗题目星按全星座顺序编号（1-8），供界面和跳板链展示。
    for i, item in enumerate(ordered, 1):
        item["seq"] = i
    return registry, ordered


REGISTRY, ORDERED = _build_registry()
BY_ID = {c["id"]: c for c in ORDERED}
DEFAULT_BY_FAMILY = dict(config.DEFAULT_CHALLENGE_BY_FAMILY)


def resolve(slug_or_family: str | None) -> str | None:
    """兼容旧版 family slug；新版直接返回卫星 challenge slug。"""
    if not slug_or_family:
        return None
    if slug_or_family in REGISTRY:
        return slug_or_family
    if slug_or_family in DEFAULT_BY_FAMILY:
        return DEFAULT_BY_FAMILY[slug_or_family]
    return None


def info(slug: str) -> dict | None:
    return REGISTRY.get(slug)


def family_of(slug: str) -> str:
    item = REGISTRY.get(slug)
    return item["family"] if item else "ground-station"


def backend_of(slug: str) -> str:
    """engine = 内置协议模拟器；tcp = 真实主机（裸字节透传）。"""
    item = REGISTRY.get(slug)
    return (item or {}).get("backend", "engine")


def target_of(slug: str) -> tuple[str, int]:
    """真实主机靶机的后端地址。"""
    item = REGISTRY.get(slug) or {}
    family = item.get("family", "")
    ext = config.EXTERNAL_TARGETS.get(family)
    if not ext:
        raise KeyError(f"challenge {slug} 没有外部靶机后端")
    return ext["host"], int(ext["port"])


def label_of(slug: str) -> str:
    item = REGISTRY.get(slug)
    return item["title"] if item else slug
