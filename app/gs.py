"""全球地面站注册表：1 个红方入口站 + 5 个敌方可攻破站。

规则：
  * 西安 GS-01 是红方自己的入口站（own）：不需要攻击、不判分、没有 flag，
    开局即控；它当前直视（仰角 ≥ 该轨道门限）的卫星就是第一批可访问目标。
  * GS-02..GS-06 是敌方地面站（attackable）：每个都是地面段目标，站在
    站控台后有蓝军 IDS（见 app/gsblue.py）实时检测异常流量与注入行为。
  * 只有已攻破的卫星，才能解锁它当前直视的敌方地面站；攻破敌方站后，
    它当前直视的卫星才解锁（"打穿地面站才拿得到直连范围"）。
  * 未攻破的敌方站不向选手暴露 direct_range（返回 null）。

本模块只做静态目录；动态可见性与门控在 app/access.py。
"""

from __future__ import annotations

from . import config

# 每个地面站的题目形态（均走 ground-console 行式控制台引擎）。
_GS_TITLES = {
    "GS-01": ("西安测控站 · 红方入口", "我方 S 波段测控天线入口站，开局已控。"
             "本站当前直视的卫星可直接作为第一批攻击目标，无需攻击本站。"),
    "GS-02": ("斯瓦尔巴站 · 极区测控台", "北极圈内的敌方测控站，站控 IDS 实时审计异常流量。"
             "攻破后解锁本站直视卫星。"),
    "GS-03": ("马德里站 · 欧洲测控台", "欧洲地面段敌方节点，站控 IDS 对 TRACK 参数做注入检测。"
             "攻破后解锁本站直视卫星。"),
    "GS-04": ("哈特比斯特胡克站 · 非洲测控台", "南半球敌方测控站，站控蓝军会阻断明显注入并封禁控制台。"
             "攻破后解锁本站直视卫星。"),
    "GS-05": ("堪培拉站 · 澳洲测控台", "南太平洋敌方测控站，站控 IDS 持续监控异常流量。"
             "攻破后解锁本站直视卫星。"),
    "GS-06": ("库鲁站 · 南美测控台", "赤道附近敌方发射场测控站，站控蓝军实时响应。"
             "攻破后解锁本站直视卫星。"),
}


def all_stations() -> list[dict]:
    return [dict(g) for g in config.GROUND_STATIONS]


def all_ids() -> list[str]:
    """全部 6 个地面站（含我方入口站）。"""
    return [g["id"] for g in config.GROUND_STATIONS]


def ids() -> list[str]:
    """敌方可攻破地面站（不含我方入口 GS-01）：判分、flag、题目清单只用这一组。"""
    return [g["id"] for g in config.GROUND_STATIONS if not g.get("primary")]


def is_own(slug: str | None) -> bool:
    return bool(slug) and slug == config.PRIMARY_GS


def is_attackable(slug: str | None) -> bool:
    return bool(slug) and any(g["id"] == slug and not g.get("primary")
                              for g in config.GROUND_STATIONS)


def info(slug: str | None) -> dict | None:
    if not slug:
        return None
    for g in config.GROUND_STATIONS:
        if g["id"] == slug:
            own = bool(g.get("primary"))
            title, summary = _GS_TITLES.get(slug, (f"{g['name']} 地面站", "地面站控制台"))
            return {
                "id": g["id"],
                "slug": g["id"],
                "name": g["name"],
                "label": g["label"],
                "lat_deg": g["lat_deg"],
                "lon_deg": g["lon_deg"],
                "primary": own,
                "own": own,
                "attackable": not own,
                "blue": not own,
                "region": g.get("region", ""),
                "alt_m": g.get("alt_m"),
                "antenna_m": g.get("antenna_m"),
                "antennas": g.get("antennas"),
                "bands": g.get("bands", ""),
                "role": g.get("role", ""),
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
