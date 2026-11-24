"""星-题注册表：每颗卫星一个独立靶场题实例。

五类漏洞引擎（family）复用同一套靶标服务实现，但每颗卫星拥有独立的
challenge slug、标题、动态 flag、会话检查点和判分记录。这样切题不是
"换一个字符串"，而是真的把链路目标星、ISL 路由和靶标实例一起换掉。
"""

from __future__ import annotations

from . import config

FAMILY_DEFS: dict[str, dict] = {
    "ground-station": {
        "label": "GS-CMD",
        "title": "地面站命令注入与明文遥测",
        "port": config.TARGET_PORTS["ground-station"],
        "summary": "星地诊断口把用户输入拼进维护命令，且遥测明文回传。利用 EXEC 拼接读取本星载荷文件。",
        "hints": [
            "先发 SCAN，看看 /tmp/satellite/ 下哪个文件名像 flag。",
            "EXEC 服务会直接拼接参数；把查看文件的命令和路径一起传进去。",
            "EXEC cat /tmp/satellite_flag.txt",
        ],
    },
    "ccsds-overflow": {
        "label": "CCSDS",
        "title": "CCSDS 帧长度有符号解析溢出",
        "port": config.TARGET_PORTS["ccsds-overflow"],
        "summary": "星载 TC 处理器把 CCSDS 无符号长度字段解析成 signed short，负长度触发相邻缓冲区回显。",
        "hints": [
            "用 SPEC 和 TM 对照 6 字节主头，长度字段在最后两字节。",
            "标准里长度是 unsigned 16-bit，但星载解析器用 signed short；让最高位为 1。",
            "TC 08 23 C1 00 FF FF，然后把回显 hex 解码成 ASCII。",
        ],
    },
    "weak-prng": {
        "label": "AUTH",
        "title": "星载认证弱 PRNG 令牌预测",
        "port": config.TARGET_PORTS["weak-prng"],
        "summary": "32 位 LCG 只下发高 16 位令牌。由两个连续输出穷举低位恢复状态，预测下一次令牌。",
        "hints": [
            "SPEC 给出递推式；TOKEN 一次下发两个连续高 16 位输出。",
            "穷举第一个 token 的低 16 位，找出能同时复现第二个 token 的完整状态。",
            "恢复 x2 后预测 next = (((1103515245 * x2 + 12345) % 2**32) >> 16)，再 AUTH <next>。",
        ],
    },
    "nav-spoof": {
        "label": "NAV",
        "title": "导航电文弱校验与序列预测",
        "port": config.TARGET_PORTS["nav-spoof"],
        "summary": "导航星广播电文使用固定步进序列与 8 位 XOR 校验。伪造下一帧序列号与校验值即可注入载荷。",
        "hints": [
            "SPEC 说明 seq 每次固定加 7（模 10000），crc 是 seq 十进制字符串的 ASCII 逐字节 XOR 再 XOR 0xA5。",
            "发 EPH 得到两帧，第二帧 seq 加 7 后就是下一帧 seq；自己算 XOR 校验。",
            "SPOOF <下一帧 seq> <crc十进制>，例如 SPOOF 21 42。",
        ],
    },
    "isl-route": {
        "label": "ISL",
        "title": "星间路由度量符号注入",
        "port": config.TARGET_PORTS["isl-route"],
        "summary": "星载路由表把 8 位链路度量解析成有符号值。注入负度量制造负环，触发路由表越界回显。",
        "hints": [
            "TOPO 给出 GW/R1/R2/TGT 四节点，ROUTE GW TGT 可以看到正常路径。",
            "链路度量被当成 signed 8-bit；十六进制 FF 会被解析成 -1。",
            "LINK R2 TGT FF 之后执行 DUMP，读取路由表越界回显中的 flag。",
        ],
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
        "hints": [
            "这是一台真机：用 ssh 连代理端口，账号 gs-ops，口令先试站点呼号加年份。",
            "登录后看 ~/station.env，再跑 sudo -l 看这个账号能免密执行什么。",
            "satctl 把参数直接拼进命令；用 ; 分隔再执行一条命令，sudo 会连同注入一起以 root 跑。",
        ],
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
                "hints": [h for h in definition["hints"]],
            }
            registry[slug] = item
            ordered.append(item)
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
