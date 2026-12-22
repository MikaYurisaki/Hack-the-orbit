"""全球地面站注册表：6 个站点，各自是一道可攻破的"地面段"目标。

规则：
  * 地面站被攻破后，它当前能直视（仰角 ≥ 该轨道门限）的卫星才"解锁"，
    成为可访问目标；未攻破前只显示编号/位置，不透露直连范围。
  * 只有已攻破的卫星，才能解锁它当前可见的地面站（例如 M02-02 过境
    斯瓦尔巴时，攻破 M02-02 就能把 GS-02 列为可攻目标）。
  * 西安 GS-01 是主攻入口，永远可访问。

本模块只做静态目录；动态可见性与门控在 app/access.py。
"""

from __future__ import annotations

from . import config

# 每个地面站的题目形态（均走 ground-console 行式控制台引擎）。
_GS_TITLES = {
    "GS-01": ("西安测控站 · 天线控制台", "主攻入口。S 波段测控天线控制台把 TRACK 参数拼进 rotctl 命令，"
             "参数注入后可读站控密钥。攻破后解锁本站直视卫星。"),
    "GS-02": ("斯瓦尔巴站 · 极区测控台", "北极圈内的测控站，覆盖高倾角 MEO 卫星。攻破后解锁本站直视卫星。"),
    "GS-03": ("马德里站 · 欧洲测控台", "欧洲地面段节点。攻破后解锁本站直视卫星。"),
    "GS-04": ("哈特比斯特胡克站 · 非洲测控台", "南半球测控站。攻破后解锁本站直视卫星。"),
    "GS-05": ("堪培拉站 · 澳洲测控台", "南太平洋测控站。攻破后解锁本站直视卫星。"),
    "GS-06": ("库鲁站 · 南美测控台", "赤道附近发射场测控站。攻破后解锁本站直视卫星。"),
}


def all_stations() -> list[dict]:
    return [dict(g) for g in config.GROUND_STATIONS]


def ids() -> list[str]:
    return [g["id"] for g in config.GROUND_STATIONS]


def info(slug: str | None) -> dict | None:
    if not slug:
        return None
    for g in config.GROUND_STATIONS:
        if g["id"] == slug:
            title, summary = _GS_TITLES.get(slug, (f"{g['name']} 地面站", "地面站控制台"))
            return {
                "id": g["id"],
                "slug": g["id"],
                "name": g["name"],
                "label": g["label"],
                "lat_deg": g["lat_deg"],
                "lon_deg": g["lon_deg"],
                "primary": bool(g.get("primary")),
                "region": g.get("region", ""),
                "title": title,
                "summary": summary,
                "family": "ground-console",
                "family_label": "GS-CTRL",
                "orbit": "ground",
                "orbit_label": "GROUND",
                "color": "#ffd166",
                "backend": "engine",
                "port": config.TARGET_PORTS["ground-console"],
            }
    return None


def is_gs(slug: str | None) -> bool:
    return bool(slug) and any(g["id"] == slug for g in config.GROUND_STATIONS)


def flag_path(team_id: str | int, gs_id: str):
    return config.FLAGS_DIR / f"{team_id}_{gs_id}.txt"
