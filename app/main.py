"""控制面：FastAPI + SQLite + WebSocket。

服务端是唯一可信状态源：轨道物理、队伍、按卫星独立动态 flag、判分、
提示扣分、重置、事件审计。每颗卫星一道题，切题即改变目标星与 ISL 路径。
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import secrets
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import access as accessmod
from . import blue as satblue
from . import bus as satbus
from . import capture as satcapture
from . import challenges, challenge_hub, config, gs as gsmod, gsblue, has, has_map, ipnet, rf, satnet
from .challenges import DEFAULT_BY_FAMILY, ORDERED, REGISTRY, resolve
from .link_proxy import LinkProxy
from .orbit import ConstellationEngine, universe_probe, universe_snapshot
from .orbit import _echo_aos, _los_in_sec
from .target import TargetService, flag_path

DB: sqlite3.Connection | None = None
ORBITS: dict[str, ConstellationEngine] = {}
ACTIVE_ORBIT = config.DEFAULT_ORBIT
EVENT_KEEP = 1500
_event_writes = 0
PROXY: LinkProxy | None = None
TARGETS: TargetService | None = None
STATE: dict = {
    "current": {}, "events": {}, "all": {}, "active": ACTIVE_ORBIT,
    "_visible": {}, "_handover_seq": {},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS teams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  token TEXT NOT NULL UNIQUE,
  port INTEGER NOT NULL,
  score INTEGER NOT NULL DEFAULT 0,
  hint_used INTEGER NOT NULL DEFAULT 0,
  solved INTEGER NOT NULL DEFAULT 0,
  flag_hash TEXT NOT NULL,
  active_challenge TEXT NOT NULL DEFAULT 'L01-01',
  created_at TEXT NOT NULL,
  password_hash TEXT NOT NULL DEFAULT '',
  password_salt TEXT NOT NULL DEFAULT '',
  last_login TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS challenges (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  port INTEGER NOT NULL,
  family TEXT NOT NULL DEFAULT '',
  orbit TEXT NOT NULL DEFAULT '',
  satellite_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS progress (
  team_id INTEGER NOT NULL,
  challenge_id INTEGER NOT NULL,
  flag_hash TEXT NOT NULL,
  hint_used INTEGER NOT NULL DEFAULT 0,
  solved INTEGER NOT NULL DEFAULT 0,
  score INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (team_id, challenge_id)
);
CREATE TABLE IF NOT EXISTS submissions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  team_id INTEGER NOT NULL,
  challenge_id INTEGER NOT NULL DEFAULT 1,
  flag_hash TEXT NOT NULL,
  correct INTEGER NOT NULL,
  ts TEXT NOT NULL,
  challenge TEXT NOT NULL DEFAULT ''
);
-- 地面段：每个地面站是一道可攻破的独立目标（GS-01..GS-06），
-- 攻破后解锁该站当前直视的卫星（见 app/access.py）。
CREATE TABLE IF NOT EXISTS gs_progress (
  team_id INTEGER NOT NULL,
  gs_id TEXT NOT NULL,
  flag_hash TEXT NOT NULL,
  solved INTEGER NOT NULL DEFAULT 0,
  score INTEGER NOT NULL DEFAULT 0,
  solved_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (team_id, gs_id)
);
-- HaaS 真题解出 → 对应星/地面站节点攻破记录（与 access.py 跳板门控共用）。
CREATE TABLE IF NOT EXISTS has_node_capture (
  team_id INTEGER NOT NULL,
  slug TEXT NOT NULL,
  node TEXT NOT NULL,
  solved_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (team_id, slug)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  type TEXT NOT NULL,
  payload TEXT NOT NULL
);
-- 每队独立侦察视野：只有进入地面站覆盖锥的卫星才会被记录。
-- 这让"不能一眼看到所有卫星"成为服务端事实，而不只是前端滤镜。
CREATE TABLE IF NOT EXISTS discovery (
  team_id INTEGER NOT NULL,
  sat_id TEXT NOT NULL,
  first_seen TEXT NOT NULL,
  PRIMARY KEY (team_id, sat_id)
);
-- 三舱推进阶段：payload 拿 flag、comms 横向登录、adcs 横向登录。
-- 这三段合起来才是"从载荷一路打到姿控"的完整攻击链，所以单独计分。
CREATE TABLE IF NOT EXISTS bus_progress (
  team_id INTEGER NOT NULL,
  sat_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  points INTEGER NOT NULL DEFAULT 0,
  ts TEXT NOT NULL,
  PRIMARY KEY (team_id, sat_id, stage)
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, ddl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if name not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.FLAGS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    challenge_hub.init_schema(conn)

    _ensure_column(conn, "teams", "active_challenge", "TEXT NOT NULL DEFAULT 'L01-01'")
    # 账号体系：口令只存 PBKDF2 派生值 + 每队独立 salt，不落明文。
    _ensure_column(conn, "teams", "password_hash", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "teams", "password_salt", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "teams", "last_login", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "challenges", "family", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "challenges", "orbit", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "challenges", "satellite_id", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "submissions", "challenge_id", "INTEGER NOT NULL DEFAULT 1")
    _ensure_column(conn, "submissions", "challenge", "TEXT NOT NULL DEFAULT ''")

    # M1 -> M3 迁移：旧 family 题目映射到该 family 的默认入口星，
    # 旧 flag 文件按 (team, challenge) 复制到新命名，历史成绩保留。
    rows = conn.execute("SELECT id, slug FROM challenges").fetchall()
    legacy_rows = [r for r in rows if r["slug"] in DEFAULT_BY_FAMILY]
    if legacy_rows:
        for row in legacy_rows:
            new_slug = DEFAULT_BY_FAMILY[row["slug"]]
            new_id = REGISTRY[new_slug]["id"]
            if new_id != row["id"]:
                conn.execute(
                    "UPDATE OR IGNORE progress SET challenge_id=? WHERE challenge_id=?",
                    (new_id, row["id"]),
                )
                conn.execute("DELETE FROM progress WHERE challenge_id=?", (row["id"],))
                conn.execute(
                    "UPDATE submissions SET challenge_id=?, challenge=? WHERE challenge_id=?",
                    (new_id, new_slug, row["id"]),
                )
            for team in conn.execute("SELECT id FROM teams").fetchall():
                old_file = flag_path(team["id"], row["slug"])
                legacy_file = config.FLAGS_DIR / f"{team['id']}.txt"
                new_file = flag_path(team["id"], new_slug)
                if new_file.exists():
                    continue
                src = old_file if old_file.exists() else legacy_file
                if src.exists():
                    new_file.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        for team in conn.execute("SELECT id, active_challenge FROM teams").fetchall():
            mapped = resolve(team["active_challenge"]) or "L01-01"
            if mapped != team["active_challenge"]:
                conn.execute("UPDATE teams SET active_challenge=? WHERE id=?", (mapped, team["id"]))
        conn.execute("DELETE FROM challenges")
        conn.commit()

    # 题库从 20 星缩到 8 道精品题：先按 slug 把旧 progress 重新映射到新 id，
    # 否则重新编号后旧成绩会被算到别的卫星头上。
    valid_slugs = [item["slug"] for item in ORDERED]
    existing_rows = conn.execute("SELECT id, slug FROM challenges").fetchall()
    if {r["slug"] for r in existing_rows} != set(valid_slugs):
        old_map = {r["id"]: r["slug"] for r in existing_rows}
        old_progress = conn.execute(
            "SELECT team_id,challenge_id,flag_hash,hint_used,solved,score FROM progress"
        ).fetchall()
        conn.execute("DELETE FROM progress")
        for r in old_progress:
            item = REGISTRY.get(old_map.get(r["challenge_id"]) or "")
            if item is None:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO progress"
                "(team_id,challenge_id,flag_hash,hint_used,solved,score) VALUES(?,?,?,?,?,?)",
                (r["team_id"], item["id"], r["flag_hash"], r["hint_used"],
                 r["solved"], r["score"]),
            )
        for sub in conn.execute(
            "SELECT id,challenge_id,challenge FROM submissions"
        ).fetchall():
            slug = sub["challenge"] or old_map.get(sub["challenge_id"])
            item = REGISTRY.get(slug or "")
            if item and sub["challenge_id"] != item["id"]:
                conn.execute(
                    "UPDATE submissions SET challenge_id=?, challenge=? WHERE id=?",
                    (item["id"], item["slug"], sub["id"]),
                )
        conn.execute("DELETE FROM challenges")
    for item in ORDERED:
        conn.execute(
            "INSERT OR REPLACE INTO challenges(id,slug,title,port,family,orbit,satellite_id)"
            " VALUES(?,?,?,?,?,?,?)",
            (item["id"], item["slug"], item["title"], item["port"],
             item["family"], item["orbit"], item["satellite_id"]),
        )

    # 老队伍的当前目标可能落在被删掉的中继星 / 已改成入口站的 GS-01 上：
    # 先统一回落到一个题星，等轨道引擎起来后再按"入口站直视范围"校正。
    valid_targets = set(valid_slugs) | set(gsmod.ids())
    fallback = valid_slugs[0] if valid_slugs else "L01-01"
    for team in conn.execute("SELECT id, active_challenge FROM teams").fetchall():
        if team["active_challenge"] not in valid_targets:
            conn.execute(
                "UPDATE teams SET active_challenge=? WHERE id=?",
                (fallback, team["id"]),
            )
    # GS-01 已改为红方入口站：不再有可攻破记录与判分行。
    conn.execute("DELETE FROM gs_progress WHERE gs_id=?", (config.PRIMARY_GS,))

    # 为每支队伍、每颗卫星建立独立的判分与 flag 记录。
    for team in conn.execute("SELECT id FROM teams").fetchall():
        for item in ORDERED:
            row = conn.execute(
                "SELECT 1 FROM progress WHERE team_id=? AND challenge_id=?",
                (team["id"], item["id"]),
            ).fetchone()
            path = flag_path(team["id"], item["slug"])
            if row:
                if not path.exists():
                    digest = write_flag(team["id"], item["slug"], new_flag(team["id"], item["slug"]))
                    conn.execute(
                        "UPDATE progress SET flag_hash=? WHERE team_id=? AND challenge_id=?",
                        (digest, team["id"], item["id"]),
                    )
                continue
            if path.exists():
                flag_hash = hashlib.sha256(path.read_text(encoding="utf-8").strip().encode()).hexdigest()
            else:
                flag_hash = write_flag(team["id"], item["slug"], new_flag(team["id"], item["slug"]))
            conn.execute(
                "INSERT INTO progress(team_id,challenge_id,flag_hash) VALUES(?,?,?)",
                (team["id"], item["id"], flag_hash),
            )

    # 每支队伍每个敌方地面站（不含入口站 GS-01）一条独立记录与独立 flag。
    for team in conn.execute("SELECT id FROM teams").fetchall():
        _ensure_gs_rows(conn, int(team["id"]))
    conn.commit()
    return conn


def gs_flag_path(team_id: str | int, gs_id: str):
    return config.FLAGS_DIR / f"{team_id}_{gs_id}.txt"


def new_gs_flag(team_id: int | str, gs_id: str) -> str:
    msg = f"{team_id}:{gs_id}:{time.time_ns()}".encode()
    mac = hmac.new(config.FLAG_SECRET.encode(), b"GS|" + msg, hashlib.sha256).hexdigest()[:16].upper()
    return f"SATCTF{{GS_{mac}}}"


def _ensure_gs_rows(conn: sqlite3.Connection, team_id: int) -> None:
    """为某队补齐 5 个敌方地面站的 flag 文件与判分记录（幂等；GS-01 是入口站不判分）。"""
    config.FLAGS_DIR.mkdir(parents=True, exist_ok=True)
    for gid in gsmod.ids():
        row = conn.execute(
            "SELECT 1 FROM gs_progress WHERE team_id=? AND gs_id=?", (team_id, gid)
        ).fetchone()
        path = gs_flag_path(team_id, gid)
        if row:
            if not path.exists():
                flag = new_gs_flag(team_id, gid)
                path.write_text(flag + "\n", encoding="utf-8")
                digest = hashlib.sha256(flag.encode()).hexdigest()
                conn.execute(
                    "UPDATE gs_progress SET flag_hash=? WHERE team_id=? AND gs_id=?",
                    (digest, team_id, gid),
                )
            continue
        if path.exists():
            digest = hashlib.sha256(path.read_text(encoding="utf-8").strip().encode()).hexdigest()
        else:
            flag = new_gs_flag(team_id, gid)
            path.write_text(flag + "\n", encoding="utf-8")
            digest = hashlib.sha256(flag.encode()).hexdigest()
        conn.execute(
            "INSERT INTO gs_progress(team_id,gs_id,flag_hash) VALUES(?,?,?)",
            (team_id, gid, digest),
        )


def add_event(event_type: str, payload: str) -> None:
    """审计事件写入。

    审计不是业务关键路径：磁盘写满或表损坏时只丢弃这条事件，
    不能让它把建队/提交请求一起打成 500。事件表保留最近 EVENT_KEEP 条。
    """
    global _event_writes
    if DB is None:
        return
    try:
        DB.execute(
            "INSERT INTO events(ts,type,payload) VALUES(?,?,?)",
            (now_iso(), event_type, payload),
        )
        _event_writes += 1
        if _event_writes % 200 == 0:
            DB.execute(
                "DELETE FROM events WHERE id NOT IN"
                " (SELECT id FROM events ORDER BY id DESC LIMIT ?)",
                (EVENT_KEEP,),
            )
        DB.commit()
    except sqlite3.Error:
        try:
            DB.rollback()
        except sqlite3.Error:
            pass


def new_flag(team_id: int | str, slug: str) -> str:
    # 真实主机靶机：flag 写在容器里，必须与平台判定一致，因此不按队伍动态生成。
    # 演示版多个队伍共用一台靶机；要按队隔离就得每队一个容器，那是下一步。
    item = REGISTRY.get(slug) or {}
    if item.get("backend") == "tcp":
        return config.OPS_FLAG
    msg = f"{team_id}:{slug}:{time.time_ns()}".encode()
    mac = hmac.new(config.FLAG_SECRET.encode(), msg, hashlib.sha256).hexdigest()[:16].upper()
    return f"SATCTF{{{mac}}}"


def write_flag(team_id: int | str, slug: str, flag: str) -> str:
    path = flag_path(team_id, slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(flag + "\n", encoding="utf-8")
    return hashlib.sha256(flag.encode()).hexdigest()


def challenge_getter(team_id: int) -> str:
    assert DB is not None
    row = DB.execute("SELECT active_challenge FROM teams WHERE id=?", (team_id,)).fetchone()
    return row["active_challenge"] if row else "L01-01"


def resolve_target(raw: str | None) -> str | None:
    """统一目标解析：卫星题 slug 或地面站 slug（GS-xx）。"""
    if not raw:
        return None
    if gsmod.is_gs(raw):
        return raw
    return resolve(raw)


def target_info(slug: str | None) -> dict | None:
    if not slug:
        return None
    item = REGISTRY.get(slug)
    if item:
        return item
    return gsmod.info(slug)


def is_relay_satellite(slug: str | None) -> bool:
    """是否星图上的纯中继星（有轨道、有 ISL，但没有载荷题/flag）。"""
    if not slug or REGISTRY.get(slug) or gsmod.is_gs(slug):
        return False
    return any(
        spec.get("id") == slug
        for specs in config.CONSTELLATIONS.values()
        for spec in specs
    )


def captured_sat_ids(team_id: int) -> set[str]:
    assert DB is not None
    rows = DB.execute(
        "SELECT c.slug FROM progress p JOIN challenges c ON c.id=p.challenge_id "
        "WHERE p.team_id=? AND p.solved=1", (team_id,)
    ).fetchall()
    out = {r["slug"] for r in rows}
    extra = DB.execute(
        "SELECT node FROM has_node_capture WHERE team_id=?", (team_id,)
    ).fetchall()
    out |= {r["node"] for r in extra if r["node"] and not r["node"].startswith("GS-")}
    return out


def captured_gs_ids(team_id: int) -> set[str]:
    """已攻破的敌方地面站（入口站 GS-01 不算攻破目标）。"""
    assert DB is not None
    rows = DB.execute(
        "SELECT gs_id FROM gs_progress WHERE team_id=? AND solved=1 AND gs_id<>?",
        (team_id, config.PRIMARY_GS),
    ).fetchall()
    return {r["gs_id"] for r in rows}


def gs_row(team_id: int, gs_id: str):
    assert DB is not None
    return DB.execute(
        "SELECT * FROM gs_progress WHERE team_id=? AND gs_id=?", (team_id, gs_id)
    ).fetchone()


def access_gate(team_id: int) -> dict:
    """实时计算本队可访问目标集合（跳板门控唯一实现）。"""
    snap = universe_snapshot(ORBITS) if ORBITS else {"nodes": [], "edges": []}
    return accessmod.evaluate(captured_sat_ids(team_id), captured_gs_ids(team_id), snap)


def access_targets(team_id: int, gate: dict) -> list[dict]:
    """攻击终端下拉框的数据源：只列当前确实可攻击的目标（地面站 + 卫星）。"""
    out: list[dict] = []
    for gid in gate.get("accessible_ground") or []:
        st = gsmod.info(gid) or {}
        out.append({
            "slug": gid, "id": gid, "kind": "ground", "orbit": "ground",
            "orbit_label": "GROUND",
            "satellite_id": gid, "satellite_label": f"{st.get('name', gid)} {gid}",
            "label": st.get("label", gid), "color": "#ffd166",
            "captured": gid in (gate.get("captured_ground") or []),
        })
    acc = set(gate.get("accessible_satellites") or [])
    for item in ORDERED:
        if item["slug"] not in acc:
            continue
        out.append({
            "slug": item["slug"], "id": item["seq"], "kind": "satellite",
            "orbit": item["orbit"],
            "orbit_label": config.ORBIT_DEFS[item["orbit"]]["short"],
            "satellite_id": item["satellite_id"],
            "satellite_label": item["satellite_label"],
            "label": item["satellite_label"], "color": item["color"],
            "captured": item["slug"] in (gate.get("captured_satellites") or []),
        })
    return out


def access_payload(team_id: int, gate: dict | None = None) -> dict:
    gate = gate or access_gate(team_id)
    blue_map = gsblue.REGISTRY.brief_map(team_id)
    stations: list[dict] = []
    for st in gate["ground_stations"]:
        item = dict(st)
        if item.get("own"):
            item["blue"] = None
        else:
            item["blue"] = blue_map.get(item["id"], {"threat": "NOMINAL", "locked": False,
                                                       "lock_left_sec": 0.0, "ids": True})
        stations.append(item)
    return {
        "enabled": config.ACCESS_GATE_ENABLED,
        "rule": "西安 GS-01 是我方入口站（开局即控，其直视卫星可直接攻击）；"
                "敌方地面站 GS-02..GS-06 开局全部可攻击，攻破后解锁它当前直视的卫星；"
                "已攻破卫星解锁其 ISL 相邻下一跳。",
        "ground_stations": stations,
        "accessible_ground": gate["accessible_ground"],
        "accessible_satellites": gate["accessible_satellites"],
        "captured_ground": gate["captured_ground"],
        "captured_satellites": gate["captured_satellites"],
        "targets": access_targets(team_id, gate),
        "counts": {
            "challenge_satellites": len(ORDERED),
            "satellites_captured": len(gate["captured_satellites"]),
            "ground_stations": len(gsmod.ids()),
            "ground_total": len(config.GROUND_STATIONS),
            "ground_captured": len(gate["captured_ground"]),
        },
    }


def discovered_ids(team_id: int) -> set[str]:
    assert DB is not None
    rows = DB.execute("SELECT sat_id FROM discovery WHERE team_id=?", (team_id,)).fetchall()
    return {r["sat_id"] for r in rows}


def record_discovery(team_id: int) -> set[str]:
    """只把此刻进入地面站视野的卫星写入该队侦察表。

    目标星绝不因为"被选题"而自动暴露：它必须真的飞过地面站，或者由
    探针沿星间链路逐跳回传身份，才会出现在这支队伍的星图上。
    """
    assert DB is not None
    found: set[str] = set()
    if config.ACCESS_GATE_ENABLED:
        # 门控开启时，"认识哪些星"只来自已经能访问的范围：
        # 未攻破地面站前不广播它当前直视的卫星清单（否则等于泄露 direct range）。
        found = set(access_gate(team_id).get("accessible_satellites") or [])
    else:
        for snapshot in STATE["all"].values():
            for sat in snapshot.get("satellites") or []:
                if sat.get("visible"):
                    found.add(sat["id"])
    if not found:
        return discovered_ids(team_id)
    before = DB.total_changes
    DB.executemany(
        "INSERT OR IGNORE INTO discovery(team_id,sat_id,first_seen) VALUES(?,?,?)",
        [(team_id, sid, now_iso()) for sid in sorted(found)],
    )
    try:
        if DB.total_changes != before:
            DB.commit()
    except sqlite3.Error:
        pass
    return discovered_ids(team_id)


def record_probe(team_id: int, ids: set[str]) -> set[str]:
    """把探针沿 ISL 回传的卫星身份写入该队侦察表。"""
    assert DB is not None
    known = discovered_ids(team_id)
    fresh = ids - known
    if fresh:
        DB.executemany(
            "INSERT OR IGNORE INTO discovery(team_id,sat_id,first_seen) VALUES(?,?,?)",
            [(team_id, sid, now_iso()) for sid in sorted(fresh)],
        )
        DB.commit()
    return known | fresh


def target_state(team_id: str | int, slug: str) -> dict:
    """靶标服务读取本队本题的链路视图，而不是全局默认视图。"""
    if gsmod.is_gs(slug):
        return LinkProxy._context(STATE["current"] or {}, slug)
    item = REGISTRY.get(slug)
    orbit = item["orbit"] if item else config.DEFAULT_ORBIT
    base = STATE["all"].get(orbit) or STATE["current"] or {}
    return LinkProxy._context(base, slug)


def refresh_state() -> None:
    """高频路径：只做一次轨道传播，不扫描 AOS/LOS。"""
    for key, engine in ORBITS.items():
        try:
            snapshot = engine.metrics().as_dict()
        except Exception:
            continue
        STATE["all"][key] = snapshot

        visible = bool(snapshot.get("visible"))
        previous_visible = STATE["_visible"].get(key)
        if previous_visible is not None and visible != previous_visible:
            add_event("aos" if visible else "los",
                      f"{key} {snapshot.get('satellite')} elev={snapshot.get('elevation_deg')}")
        STATE["_visible"][key] = visible

        seq = int(snapshot.get("handover_seq", 0) or 0)
        previous_seq = STATE["_handover_seq"].get(key)
        if previous_seq is not None and seq != previous_seq:
            hoop = snapshot.get("handover") or {}
            add_event("handover",
                      f"{hoop.get('from', '?')} -> {hoop.get('to', '?')} "
                      f"@ {hoop.get('at', '')} (seq {seq})")
        STATE["_handover_seq"][key] = seq

    STATE["current"] = current_snapshot()


def update_events() -> None:
    """低频路径：AOS/LOS 与下次切换预测，30 秒一次。"""
    for key, engine in ORBITS.items():
        try:
            STATE["all"].setdefault(key, {}).update(engine.next_events())
        except Exception:
            pass
    STATE["events"] = {
        k: {x: STATE["all"][k].get(x) for x in (
            "next_aos", "next_los", "next_handover", "next_handover_to",
            "next_route_open", "next_route_open_s", "next_route_open_via",
            "next_route_open_target",
        )}
        for k in STATE["all"]
    }


async def resolve_upstream(team_id: int, slug: str, family: str, orbit: str):
    """把本队本星解析成一台 sat-os 容器的地址。

    凭据在这里注入：flag、通信舱/姿控舱口令、会话 token。容器本身不联网，
    唯一入口是链路代理，所以这些值只会出现在这一颗星上。
    """
    assert DB is not None
    if not satnet.SATNET.covers(family):
        return None
    row = DB.execute("SELECT token FROM teams WHERE id=?", (team_id,)).fetchone()
    if not row:
        return None
    path = flag_path(team_id, slug)
    try:
        flag = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    bus = satbus.REGISTRY.get(team_id, slug)
    env = {
        "RANGE_TOKEN": row["token"],
        "RANGE_FLAG": flag,
        "RANGE_COMMS_KEY": bus.comms_token,
        "RANGE_ADCS_KEY": bus.adcs_token,
    }
    return await satnet.SATNET.ensure(team_id, slug, env, family, orbit or "leo")


def current_snapshot() -> dict:
    """高频轨道快照 + 低频接触窗口预测。代理和首屏都读这个合并视图。"""
    base = STATE["all"].get(ACTIVE_ORBIT, {})
    return {**base, **STATE["events"].get(ACTIVE_ORBIT, {})}


async def tick() -> None:
    while True:
        refresh_state()
        # 姿态动力学比轨道慢一个量级：真实卫星从控制发散到轮子饱和要几分钟，
        # 这里保留同样的"慢慢偏出去"的节奏，否则玩家还没看清链路就断了。
        satbus.REGISTRY.tick(0.5 * config.SIM_SPEED * 0.25)
        # 地面站站控 IDS 的遏制/封禁/恢复计时：与交付形态无关，两种形态都跑。
        try:
            gsblue.REGISTRY.tick()
        except Exception:
            pass
        # 蓝军在占领判定之前行动：FDIR 遏制/复位会改变排他性与三舱状态，
        # 红队必须持续维持控制，而不是打穿一次就永久标记。
        if config.edition_feature("blue"):
            try:
                satblue.REGISTRY.tick()
            except Exception:
                pass
        # 占领判定必须跟着三舱物理状态走：安全模式被关掉、姿态真的偏出去之后
        # 才开始计保持时间，运营方一修复就立刻失守。
        if config.edition_feature("capture"):
            try:
                satcapture.REGISTRY.refresh()
            except Exception:
                pass
        await asyncio.sleep(0.5)


async def _warm_container(team_id: int, slug: str, family: str, orbit: str) -> None:
    try:
        await resolve_upstream(team_id, slug, family, orbit)
    except Exception:
        pass


async def satos_reaper() -> None:
    """闲置容器回收。演示时同一时刻只有一两个容器活着。"""
    while True:
        await asyncio.sleep(300)
        try:
            await satnet.SATNET.reap()
        except Exception:
            pass


async def refresh_events() -> None:
    while True:
        try:
            update_events()
        except Exception:
            pass
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global DB, PROXY, TARGETS
    DB = init_db()
    satcapture.REGISTRY.bind_db(lambda: DB)
    satcapture.REGISTRY.bind_event_hook(add_event)
    satcapture.REGISTRY.load()
    satblue.REGISTRY.bind_event_hook(add_event)
    gsblue.REGISTRY.bind_event_hook(add_event)
    ORBITS.update({key: ConstellationEngine(key) for key in config.ORBIT_DEFS})
    has.load()  # 恢复 HAS 真题已发题目，重启不换 flag
    refresh_state()
    update_events()
    reconcile_team_targets()

    satbus.REGISTRY.bind_stage_hook(award_bus_stage)
    PROXY = LinkProxy(lambda: STATE["current"], challenge_getter, resolve_upstream)
    TARGETS = TargetService(target_state)
    await TARGETS.start_all()

    rows = DB.execute("SELECT id, port FROM teams").fetchall()
    for row in rows:
        try:
            await PROXY.start(row["port"], row["id"])
        except OSError:
            pass

    tick_task = asyncio.create_task(tick())
    events_task = asyncio.create_task(refresh_events())
    reaper_task = asyncio.create_task(satos_reaper())
    add_event("boot", "multi-orbit per-satellite challenge range started")
    try:
        yield
    finally:
        tick_task.cancel()
        events_task.cancel()
        reaper_task.cancel()
        if PROXY:
            await PROXY.stop_all()
        if TARGETS:
            await TARGETS.stop_all()
        if DB:
            DB.close()


app = FastAPI(title="Space Cyber Range M3 · Per-Satellite Challenges", lifespan=lifespan)


@app.exception_handler(sqlite3.Error)
async def _storage_error(request, exc: sqlite3.Error):
    """存储不可写时给出可读的 503，而不是一句 HTTP 500。"""
    full = "full" in str(exc).lower()
    return JSONResponse(
        status_code=503,
        content={
            "error": "storage_full" if full else "storage_error",
            "detail": "服务端磁盘已满，无法写入队伍与判分数据" if full else f"数据库异常：{exc}",
        },
    )


class TeamIn(BaseModel):
    name: str
    password: str | None = None


class LoginIn(BaseModel):
    name: str
    password: str


class TokenIn(BaseModel):
    token: str


class SubmitIn(BaseModel):
    token: str
    flag: str
    challenge: str | None = None


class ResetIn(BaseModel):
    token: str
    challenge: str | None = None


class OrbitIn(BaseModel):
    orbit: str


class ChallengeIn(BaseModel):
    token: str
    slug: str


class ProbeIn(BaseModel):
    token: str
    satellite: str


class CaptureClaimIn(BaseModel):
    token: str
    satellite: str
    comms_key: str
    adcs_key: str


def team_by_token(token: str):
    assert DB is not None
    return DB.execute("SELECT * FROM teams WHERE token=?", (token,)).fetchone()


def edition_guard(feature: str):
    """当前形态没有这个能力时返回 404，前端不会误以为接口坏了。"""
    if config.edition_feature(feature):
        return None
    return JSONResponse(
        status_code=404,
        content={"error": "feature_disabled", "edition": config.EDITION,
                 "feature": feature},
    )


def edition_payload() -> dict:
    return {
        "edition": config.EDITION,
        "edition_label": config.EDITION_FEATURES[config.EDITION]["label"],
        "features": dict(config.EDITION_FEATURES[config.EDITION]),
    }


def progress_row(team_id: int, slug: str):
    assert DB is not None
    item = REGISTRY.get(slug)
    if item is None:
        return None
    return DB.execute(
        "SELECT * FROM progress WHERE team_id=? AND challenge_id=?",
        (team_id, item["id"]),
    ).fetchone()


def total_score(team_id: int) -> int:
    assert DB is not None
    row = DB.execute("SELECT COALESCE(SUM(score),0) AS s FROM progress WHERE team_id=?", (team_id,)).fetchone()
    bus_row = DB.execute(
        "SELECT COALESCE(SUM(points),0) AS s FROM bus_progress WHERE team_id=?", (team_id,)
    ).fetchone()
    gs_row_score = DB.execute(
        "SELECT COALESCE(SUM(score),0) AS s FROM gs_progress WHERE team_id=?", (team_id,)
    ).fetchone()
    # 控制度是持续积分，和一次性解题分并列计入总分。
    # CTF 公开版没有占领玩法，切换形态后也不把历史占领分带进公开榜。
    capture_points = (satcapture.REGISTRY.total_points(team_id)
                      if config.edition_feature("capture") else 0)
    return int(row["s"]) + int(bus_row["s"]) + capture_points + int(gs_row_score["s"])


def award_bus_stage(team_id: int, sat_id: str, stage: str, points: int) -> None:
    """三舱阶段计分。重复上报不会重复加分（主键去重）。"""
    if DB is None:
        return
    try:
        DB.execute(
            "INSERT OR IGNORE INTO bus_progress(team_id,sat_id,stage,points,ts)"
            " VALUES(?,?,?,?,?)",
            (int(team_id), sat_id, stage, int(points), now_iso()),
        )
        DB.execute("UPDATE teams SET score=? WHERE id=?", (total_score(int(team_id)), int(team_id)))
        DB.commit()
        add_event("bus_stage", f"team#{team_id} {sat_id} {stage} +{points}")
    except sqlite3.Error:
        pass


def nc_command(port: int) -> str:
    return f"nc {config.SERVER_PUBLIC_HOST} {port}"


def connect_command(slug: str, port: int) -> str:
    """真实主机用 ssh 直连代理端口；模拟靶标仍用 nc。"""
    item = REGISTRY.get(slug) or {}
    if item.get("backend") == "tcp":
        user = (item.get("access") or {}).get("user", "root")
        return f"ssh -p {port} {user}@{config.SERVER_PUBLIC_HOST}"
    return nc_command(port)


_OPS_PROBE: dict[str, float | bool] = {"ts": 0.0, "ok": False}


async def ops_target_reachable() -> bool:
    """G05 真机靶标的存活探测，结果缓存 15s（health 会被前端反复调用）。"""
    now = time.time()
    if now - float(_OPS_PROBE["ts"]) < 15:
        return bool(_OPS_PROBE["ok"])
    ext = config.EXTERNAL_TARGETS.get("ground-ops")
    ok = False
    if ext:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(ext["host"], int(ext["port"])), 1.0
            )
            writer.close()
            ok = True
        except Exception:
            ok = False
    _OPS_PROBE.update(ts=now, ok=ok)
    return ok


@app.get("/api/health")
async def health():
    # 磁盘写满会让 SQLite 直接拒绝写入并连带建队/判分失败，这里提前暴露
    usage = shutil.disk_usage(config.DATA_DIR)
    free_mb = usage.free // (1024 * 1024)
    return {
        "ok": True,
        **edition_payload(),
        "active_orbit": ACTIVE_ORBIT,
        "orbits": list(config.ORBIT_DEFS),
        "satellites": {k: len(config.CONSTELLATIONS[k]) for k in config.ORBIT_DEFS},
        "challenges": len(ORDERED),
        "access_gate": config.ACCESS_GATE_ENABLED,
        "ground_stations": len(config.GROUND_STATIONS),
        "ground_attackable": len(gsmod.ids()),
        "gs_blue_mode": config.GS_BLUE_MODE,
        "max_isl_hops": config.MAX_ISL_HOPS,
        "contact_gate": config.CONTACT_GATE_ENABLED,
        "ipnet": {"network": ipnet.GROUND_NET, "space": ipnet.SPACE_NET,
                  "ttc_hardened": ipnet.TTC_HARDENED, "enabled": True},
        "rf": {"enabled": True, "bands": list(rf.BANDS),
               "gnss_birds": len(rf.GNSS_BIRDS),
               "threshold_db": rf.JAM_THRESHOLD_DB},
        "blue_mode": config.BLUE_MODE,
        "tle_fetched": STATE["current"].get("tle_fetched", False),
        "satellite": STATE["current"].get("satellite"),
        "disk_free_mb": free_mb,
        "storage_ok": free_mb > 200,
        # 磁盘水位分级：同机邻居日志暴涨时，演示前能一眼看出风险。
        # critical 时建队/判分随时可能 503，需要立刻腾空间而不是开演示。
        "disk_level": "critical" if free_mb < 512 else ("warn" if free_mb < 2048 else "ok"),
        "satos": await satnet.SATNET.stats(),
        "ops_target": {
            "host": config.EXTERNAL_TARGETS.get("ground-ops", {}).get("host"),
            "port": config.EXTERNAL_TARGETS.get("ground-ops", {}).get("port"),
            "reachable": await ops_target_reachable(),
        },
    }


def _link_payload(base: dict, token: str | None = None, scope: str = "") -> dict:
    if token and DB is not None:
        team = team_by_token(token)
        if team is not None:
            slug = challenge_getter(team["id"])
            item = REGISTRY.get(slug)
            orbit = item["orbit"] if item else ACTIVE_ORBIT
            if gsmod.is_gs(slug):
                # 地面站目标没有星上姿态；保留当前轨道快照的其余字段给态势页。
                gsnap = STATE["all"].get(orbit) or STATE["current"] or {}
                base = {**gsnap, **LinkProxy._context(gsnap, slug)}
            else:
                base = LinkProxy._context(STATE["all"].get(orbit) or base, slug)
                base = LinkProxy.attach_attitude(base, team["id"], slug)
            payload = {**base, **STATE["events"].get(orbit, {})}
            seen = record_discovery(team["id"])
            payload["discovered_ids"] = sorted(seen)
            if scope == "visible":
                payload["satellites"] = [
                    s for s in payload.get("satellites", [])
                    if s.get("id") in seen or s.get("visible")
                ]
                payload["challenge_routes"] = {
                    k: v for k, v in (payload.get("challenge_routes") or {}).items()
                    if k in seen or k == slug
                }
            return payload
    return {**base, **STATE["events"].get(ACTIVE_ORBIT, {})}


_CONTACT_CACHE: dict[str, tuple[float, dict]] = {}


@app.get("/api/contact")
async def contact(sat: str):
    """目标星的直连窗口：现在能不能直连、还能撑多久、下次 AOS 还有多久。

    必须按卫星逐颗算，不能拿"当前接入星"的 AOS 顶替：锁定 G02 和锁定
    L01-01 的窗口完全不是一回事。GEO 恒定可见，`los_in_sec=None` 表示
    预测范围内不会失联，前端据此显示"恒定可见"。
    """
    item = REGISTRY.get(sat)
    orbit = item["orbit"] if item else next(
        (k for k, specs in config.CONSTELLATIONS.items() if any(s["id"] == sat for s in specs)), None
    )
    if orbit is None:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    engine = ORBITS.get(orbit)
    if engine is None:
        return JSONResponse(status_code=503, content={"error": "orbit_engine_unavailable"})
    # LEO 一个过境只有几分钟，缓存长了倒计时就对不上；GEO 几何几乎不变。
    ttl = {"leo": 4.0, "meo": 15.0, "geo": 60.0}.get(orbit, 8.0)
    hit = _CONTACT_CACHE.get(sat)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    idx = engine.index_by_id.get(sat)
    if idx is None:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    now = engine.sim_now()
    member = engine.members[idx]
    m = member.metrics(now)
    visible = bool(m.visible)
    elev = float(m.elevation_deg)
    data = {
        "satellite": sat,
        "orbit": orbit,
        "ts": now.isoformat(),
        "direct": visible,
        "elevation_deg": round(elev, 2),
        "min_elev_deg": round(float(member.min_elev), 2),
        "los_in_sec": _los_in_sec(engine, idx, now) if visible else None,
        "aos_in_sec": None if visible else _echo_aos(engine, idx, now, elev),
        # 倒计时按仿真时间走：课堂演示常用 2~3 倍速，前端不按倍率换算就会跳秒。
        "sim_speed": config.SIM_SPEED,
    }
    _CONTACT_CACHE[sat] = (time.monotonic(), data)
    return data


@app.get("/api/link")
async def link(token: str | None = None, scope: str = ""):
    return _link_payload(STATE["current"], token, scope)


@app.get("/api/access")
async def access_status(token: str | None = None):
    """跳板门控状态：可攻击目标、各站解锁情况、攻破后的直连范围。"""
    team = team_by_token(token) if (token and DB is not None) else None
    if token and DB is not None and team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    if team is None:
        return {
            "enabled": config.ACCESS_GATE_ENABLED,
            "ground_stations": [
                {**{k: v for k, v in gsmod.info(g["id"]).items()
                    if k in ("id", "name", "label", "lat_deg", "lon_deg", "region",
                             "alt_m", "antenna_m", "antennas", "bands", "role",
                             "primary", "own", "attackable", "blue")},
                 "captured": bool(g.get("primary")),
                 "accessible": bool(g.get("primary")),
                 "direct_range": None, "direct_now": None, "direct_count": None,
                 "solved": bool(g.get("primary"))}
                for g in config.GROUND_STATIONS
            ],
            "targets": [],
        }
    gate = access_gate(team["id"])
    return {"enabled": config.ACCESS_GATE_ENABLED, **access_payload(team["id"], gate)}


@app.get("/api/universe")
async def universe(token: str | None = None, scope: str = ""):
    """三轨道混合星座快照：一次给出全部卫星、全部 ISL 与直连统计。"""
    data = universe_snapshot(ORBITS)
    # 硬件接口星与多地面站：前端据此标注占位星、画六站，虚拟端不暴露更多语义。
    data["hardware_interfaces"] = list(config.HARDWARE_INTERFACE_SATS)
    data["ground_stations"] = [dict(gs) for gs in config.GROUND_STATIONS]
    data["access_gate"] = config.ACCESS_GATE_ENABLED
    team = team_by_token(token) if (token and DB is not None) else None
    if team is not None:
        gate = access_gate(team["id"])
        data["access"] = access_payload(team["id"], gate)
        data["ground_stations"] = gate["ground_stations"]
        seen = discovered_ids(team["id"])
        if scope == "visible":
            # 只画"此刻在地面站眼里存在"的星：已侦察出来的，加上当前直连或雷达能照到的。
            # 雷达照到的还没身份，属于待探测目标；雷达圈外的完全不渲染。
            data["nodes"] = [
                n for n in data["nodes"]
                if n["id"] in seen or n.get("direct") or n.get("radar")
            ]
            ids = {n["id"] for n in data["nodes"]}
            data["edges"] = [e for e in data["edges"] if e["a"] in ids and e["b"] in ids]
            data["filtered"] = True
            # 常驻链路同样按可见范围裁剪：链路两端都必须是已知/可见目标，
            # 不能借 backbone 把雷达圈外卫星的身份或位置漏出去。
            bb = data.get("backbone")
            if isinstance(bb, dict) and bb.get("enabled", True):
                gs_ids = {g["id"] for g in config.GROUND_STATIONS}
                bb["isl_links"] = [l for l in (bb.get("isl_links") or [])
                                   if l.get("a") in ids and l.get("b") in ids]
                bb["downlinks"] = [d for d in (bb.get("downlinks") or [])
                                   if d.get("sat") in ids and d.get("gs") in gs_ids]
                bb["routes"] = {
                    k: v for k, v in (bb.get("routes") or {}).items()
                    if k in ids and all(p in ids or p in gs_ids for p in (v.get("path") or []))
                }
                for st in (bb.get("stations") or {}).values():
                    st["served"] = [s for s in (st.get("served") or []) if s in ids]
                    st["visible"] = [s for s in (st.get("visible") or []) if s in ids]
        # 姿态是每队独立的：同一颗星，被你打坏之后在你的图上就是失控的。
        for node in data["nodes"]:
            node["attitude"] = satbus.REGISTRY.quality(team["id"], node["id"])
    return data


def _ipnet_view(token: str | None) -> tuple[dict, list[dict], int | None, dict, set[str]]:
    """IP 层公用投影：轨道快照 + 该队可见的星 + 该队姿态 + RF 压制中的星。"""
    snap = universe_snapshot(ORBITS)
    team = team_by_token(token) if (token and DB is not None) else None
    tid = int(team["id"]) if team else None
    seen = discovered_ids(tid) if tid is not None else set()
    attitudes: dict = {}
    if tid is not None:
        # 未侦察出的星仍作为"网络节点"存在，但不暴露身份标签；符合识别即权限。
        for n in snap["nodes"]:
            if n["id"] not in seen:
                n["label"] = "UNIDENTIFIED"
            q = satbus.REGISTRY.quality(tid, n["id"])
            attitudes[n["id"]] = {
                "extra_loss": q["extra_loss"],
                "bandwidth_scale": q["bandwidth_scale"],
                "state": q["attitude_state"],
            }
    jammed = rf.jammed_satellites(tid if tid is not None else 0, snap)
    return snap, ipnet.build_nodes(snap), tid, attitudes, jammed


@app.get("/api/net/topology")
async def net_topology(token: str | None = None):
    """逻辑 IP 全网视图：节点编址 + 从轨道实时算出的路由表。"""
    snap, nodes, tid, attitudes, jammed = _ipnet_view(token)
    rows = ipnet.route_table(snap, nodes, attitudes=attitudes, jammed=jammed)
    return {
        "network": "10.32.0.0/16",
        "segments": {"ground": ipnet.GROUND_NET, "space": ipnet.SPACE_NET},
        "ts": snap.get("ts"),
        "nodes": [{k: v for k, v in n.items() if k not in ("ecef_km",)} for n in nodes],
        "routes": rows,
        "src": ipnet.DEFAULT_SRC_IP,
        "jammed_sats": sorted(jammed),
        "tc": {"direct": sum(1 for r in rows if r["status"] == "DIRECT"),
               "relay": sum(1 for r in rows if r["status"] == "RELAY"),
               "hardened": sum(1 for r in rows if r["status"] == "HARDENED"),
               "jammed": sum(1 for r in rows if r["status"] == "JAMMED")},
    }


@app.post("/api/net/shell")
async def net_shell(request: Request):
    """用户态网络 shell：ping / nc / ip route / help。连通性由轨道算。"""
    body = await request.json()
    token = body.get("token")
    line = str(body.get("command") or "")[:200]
    snap, nodes, tid, attitudes, jammed = _ipnet_view(token)
    out = ipnet.shell(line, snap, nodes, attitudes=attitudes, jammed=jammed)
    out["team"] = tid
    return out


@app.get("/api/net/telemetry")
async def net_telemetry(sat: str = "", token: str | None = None):
    """测控站遥测只读视图：公开 CCSDS 风格帧，不含任何攻陷能力。

    这是纪要把测控站做成硬边界后的唯一出口：地面看到的状态来自星上，
    攻击者只能让遥测"显示假状态"（需先在空间段拿到 TT&C 应答机），
    不能直接打进测控站服务器。
    """
    team = team_by_token(token) if (token and DB is not None) else None
    tid = int(team["id"]) if team else None
    if not sat:
        sat = (team["active_challenge"] if team else "L01-01") or "L01-01"
    bus = satbus.REGISTRY.get(tid, sat) if tid is not None else None
    q = bus.quality() if bus else {}
    snap = universe_snapshot(ORBITS)
    node = next((n for n in snap["nodes"]
                 if (n["id"] == sat)), None)
    # CCSDS 风格：同步头 + 长度 + 遥测字，仅展示字段，供公开协议教学。
    frame = {
        "sync": "1ACFFC1D",
        "apid": 0x2B,
        "seq": int(time.time()) & 0x3FFF,
        "length": 12,
        "fields": {
            "satellite": sat,
            "attitude_state": q.get("attitude_state", "NOMINAL"),
            "pointing_error_deg": q.get("pointing_error_deg", 0.0),
            "link_margin_db": q.get("link_margin_db", 0.0),
            "elevation_deg": (node or {}).get("elevation_deg", 0.0),
        },
        "source": "ttc-station:telemetry-ro",
        "access": "READ_ONLY",
    }
    return {"frame": frame, "hardened": True,
            "note": "测控站为隔离网，仅提供星上遥测只读视图；ttc_hardened"}


# ---------------------------------------------------------------- 无线对抗层（RF / GNSS）

def _rf_tid(token: str | None) -> int:
    team = team_by_token(token) if (token and DB is not None) else None
    return int(team["id"]) if team else 0


def _rf_status(token: str | None) -> dict:
    snap = universe_snapshot(ORBITS)
    when = datetime.fromisoformat(snap["ts"].replace("Z", "+00:00")) if snap.get("ts") else None
    return rf.status(_rf_tid(token), snap, when)


@app.get("/api/rf/status")
async def rf_status(token: str | None = None):
    """无线对抗态势：干扰机评估、被压制卫星、GNSS 可见星与定位解算。"""
    return _rf_status(token)


@app.post("/api/rf/jam")
async def rf_jam(request: Request):
    """开启 / 关闭干扰机。band=sband 目标为卫星，band=l1 目标为导航接收机。"""
    body = await request.json()
    tid = _rf_tid(body.get("token"))
    action = str(body.get("action") or "on").lower()
    if action == "off":
        rf.set_jammer(tid, on=False)
    else:
        rf.set_jammer(
            tid, on=True,
            band=str(body.get("band") or rf.BAND_SBAND),
            target=(str(body.get("target")) if body.get("target") else None),
            eirp_dbw=body.get("eirp_dbw", 60.0),
            lat=body.get("lat"),
            lon=body.get("lon"),
        )
    return _rf_status(body.get("token"))


@app.post("/api/rf/spoof")
async def rf_spoof(request: Request):
    """注入 / 撤销 GNSS 星历欺骗（卫星广播位置偏移 + 钟差）。"""
    body = await request.json()
    tid = _rf_tid(body.get("token"))
    action = str(body.get("action") or "on").lower()
    if action == "off":
        rf.set_spoof(tid, on=False)
    else:
        rf.set_spoof(
            tid, on=True,
            north_km=body.get("north_km", 0.0),
            east_km=body.get("east_km", 0.0),
            up_km=body.get("up_km", 0.0),
            clock_bias_us=body.get("clock_bias_us", 0.0),
            lat=body.get("lat"),
            lon=body.get("lon"),
        )
    return _rf_status(body.get("token"))


@app.post("/api/rf/reset")
async def rf_reset(request: Request):
    """清空本队的干扰机与欺骗状态。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    token = body.get("token") if isinstance(body, dict) else None
    rf.reset(_rf_tid(token))
    return _rf_status(token)


# ---------- Hack-a-Sat 2020 真题靶场（按节点绑定 + 实时门控） ----------
def _has_node_item(team_id: int, token: str, slug: str) -> dict | None:
    """单题的节点状态：与首页、靶场页、攻击页共用同一份投影。"""
    snap = has_map.build(
        ORBITS, team_id, access_gate(team_id), captured_has_nodes(team_id),
        has.status, token,
    )
    return snap["items"].get(slug)


def captured_has_nodes(team_id: int) -> set[str]:
    assert DB is not None
    rows = DB.execute("SELECT node FROM has_node_capture WHERE team_id=?", (team_id,)).fetchall()
    return {r["node"] for r in rows if r["node"]}


@app.get("/api/has/nodes")
async def has_nodes(token: str = ""):
    """全部 HaaS 题的节点绑定与实时可达状态（三视图同步唯一数据源）。"""
    team = team_by_token(token) if token else None
    tid = team["id"] if team else 0
    return has_map.build(ORBITS, tid, access_gate(tid), captured_has_nodes(tid),
                         has.status if team else None, token)


@app.post("/api/has/open")
async def has_open(request: Request):
    """开题：先校验节点可达，再分配该队 SEED/FLAG，返回 nc 与附件地址。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    token = (body.get("token") or "") if isinstance(body, dict) else ""
    slug = (body.get("slug") or "antenna") if isinstance(body, dict) else "antenna"
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    if slug not in has.DEPLOYED:
        return JSONResponse(status_code=404, content={"error": "not_deployed"})
    item = _has_node_item(team["id"], token, slug)
    # 过境门控只决定"何时能开题"。已经开过题的队伍，即使目标星此刻转出视野/链路，
    # 仍可重新取回同一道题（seed/flag 不变），不因卫星运动丢失进度。
    already = bool(has.status(team["id"], token, slug).get("opened"))
    if item and item["state"] == "OUT" and not already:
        return JSONResponse(status_code=403, content={
            "error": "node_out_of_range", "node": item["node"],
            "message": f"目标节点 {item['node']} 当前不在通信范围内，等待过境或先攻破前置节点。",
        })
    out = has.issue(team["id"], token, slug)
    out["node"] = item["node"] if item else config.HAS_NODE_MAP.get(slug)
    out["node_label"] = item["node_label"] if item else ""
    out["node_kind"] = item["node_kind"] if item else ""
    out["state"] = item["state"] if item else "DIRECT"
    out["opened"] = True
    out["los_in_sec"] = item.get("los_in_sec") if item else None
    out["aos_in_sec"] = item.get("aos_in_sec") if item else None
    return out


@app.get("/api/has/status")
async def has_status(token: str = "", slug: str = "antenna"):
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    st = has.status(team["id"], token, slug)
    item = _has_node_item(team["id"], token, slug)
    if item:
        st.update({"node": item["node"], "state": item["state"],
                   "los_in_sec": item.get("los_in_sec"), "aos_in_sec": item.get("aos_in_sec")})
    return st


@app.post("/api/has/submit")
async def has_submit(request: Request):
    """提交 flag：判分正确后写节点攻破记录，驱动 access.py 解锁视野/下一跳。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    token = (body.get("token") or "") if isinstance(body, dict) else ""
    flag = (body.get("flag") or "") if isinstance(body, dict) else ""
    slug = (body.get("slug") or "antenna") if isinstance(body, dict) else "antenna"
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    item = _has_node_item(team["id"], token, slug)
    # 判据只看 flag 本身（由队伍 + 题号派生的 seed 决定，与卫星实时位置无关）。
    # 卫星此刻在不在通信范围，最多影响"开题"这一步，不能影响已经拿到的答案判分。
    result = has.submit(team["id"], token, flag, slug)
    if result.get("ok"):
        node = (item or {}).get("node") or config.HAS_NODE_MAP.get(slug)
        if node:
            now = now_iso()
            if node.startswith("GS-") and node != config.PRIMARY_GS:
                _ensure_gs_rows(DB, team["id"])
                digest = hashlib.sha256(str(flag).encode()).hexdigest()
                DB.execute(
                    "UPDATE gs_progress SET solved=1, score=?, solved_at=? WHERE team_id=? AND gs_id=?",
                    (config.GS_CHALLENGE_POINTS, now, team["id"], node),
                )
            DB.execute(
                "INSERT OR IGNORE INTO has_node_capture(team_id,slug,node,solved_at) VALUES(?,?,?,?)",
                (team["id"], slug, node, now),
            )
            if not node.startswith("GS-"):
                record_probe(team["id"], {node})
                from . import effects
                eff = effects.apply(team["id"], slug, node)
                if eff:
                    result["effect"] = eff
                    add_event("node_effect", json.dumps(
                        {"team": team["id"], "node": node, "challenge": slug,
                         "effect": eff["kind"], "bias_deg": eff["bias_deg"]}))
            result["node"] = node
            DB.commit()
        add_event("has_solved", json.dumps({"team": team["id"], "challenge": slug, "node": node}))
    return result


@app.get("/api/has/attachment")
async def has_attachment(token: str = "", slug: str = "antenna"):
    """按队按题下发附件（用该队 SEED/FLAG 生成，等价官方 generator 产物）。"""
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    return has.attachment_response(token, slug, team["id"])


_INTERNAL_ACTIONS = {
    ("bus", "overview"): lambda p: "BUS",
    ("payload", "compromise"): lambda p: "BUS",
    ("comms", "auth"): lambda p: f"BUS LOGIN comms {p}",
    ("comms", "status"): lambda p: "BUS COMMS STATUS",
    ("comms", "neighbors"): lambda p: "BUS COMMS NEIGHBORS",
    ("comms", "keys"): lambda p: "BUS COMMS KEYS",
    ("comms", "diag"): lambda p: "BUS COMMS DIAG",
    ("adcs", "auth"): lambda p: f"BUS LOGIN adcs {p}",
    ("adcs", "status"): lambda p: "BUS ADCS STATUS",
    ("adcs", "wheel"): lambda p: "BUS ADCS WHEEL",
    ("adcs", "param"): lambda p: "BUS ADCS PARAM " + p.replace("=", " ", 1),
}


@app.post("/internal/bus")
async def internal_bus(request: Request):
    """星上 satctl 的总线入口。

    只接受容器网段与回环：容器不能出网，这个接口也不会出现在公网路径上。
    凭据在请求体里，服务端仍按 token + 卫星校验一次，容器被攻破也换不了星。
    """
    assert DB is not None
    client = request.client.host if request.client else ""
    if not (client.startswith("127.") or client.startswith("172.32.")):
        return JSONResponse(status_code=403, content={"error": "internal only"})
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"error": "bad_json"})
    token = str(body.get("token") or "")
    sat = str(body.get("sat") or "")
    module = str(body.get("module") or "").lower()
    action = str(body.get("action") or "").lower()
    param = str(body.get("param") or "")
    row = DB.execute("SELECT * FROM teams WHERE token=?", (token,)).fetchone()
    if row is None:
        return Response("总线拒绝：会话无效或已过期。\n", media_type="text/plain; charset=utf-8")
    if sat not in REGISTRY:
        return Response("总线拒绝：未知卫星。\n", media_type="text/plain; charset=utf-8")
    build = _INTERNAL_ACTIONS.get((module, action))
    if build is None:
        return Response(f"总线拒绝：未知操作 {module}/{action}。\n",
                        media_type="text/plain; charset=utf-8")
    team_id = row["id"]
    if (module, action) == ("payload", "compromise"):
        reply = satbus.REGISTRY.mark_payload(team_id, sat)
        add_event("payload", f"team {team_id} took the payload bus on {sat}")
        return Response(reply, media_type="text/plain; charset=utf-8")
    cmd = build(param)
    ctx = {}
    try:
        ctx = LinkProxy._context(STATE["all"].get(ACTIVE_ORBIT) or {}, sat)
    except Exception:
        ctx = {}
    reply = satbus.handle_command(team_id, sat, cmd, ctx) or ""
    return Response(reply.rstrip() + "\n", media_type="text/plain; charset=utf-8")


@app.get("/api/bus")
async def bus_status(token: str, sat: str | None = None):
    """三舱攻击链状态：载荷 / 通信 / 姿控各自是否被接管，以及姿态遥测。"""
    assert DB is not None
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    slug = sat or challenge_getter(team["id"])
    if slug not in REGISTRY:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    module = satbus.REGISTRY.get(team["id"], slug).summary()
    rows = DB.execute(
        "SELECT sat_id,stage,points,ts FROM bus_progress WHERE team_id=? ORDER BY ts",
        (team["id"],),
    ).fetchall()
    item = REGISTRY[slug]
    return {
        "satellite": slug,
        "orbit": item["orbit"],
        "module": module,
        "chain": [
            {"stage": "payload", "label": "载荷舱", "done": module["payload_owned"],
             "points": 0},
            {"stage": "comms", "label": "通信舱", "done": module["stages"]["comms"],
             "points": satbus.STAGE_POINTS["comms"]},
            {"stage": "adcs", "label": "姿控舱", "done": module["stages"]["adcs"],
             "points": satbus.STAGE_POINTS["adcs"]},
            {"stage": "sync", "label": "协同接管", "done": module["synced"],
             "points": satbus.STAGE_POINTS["sync"]},
        ],
        "stages": [dict(r) for r in rows],
        "bonus": sum(int(r["points"]) for r in rows),
    }


@app.post("/api/bus/reset")
async def bus_reset(body: ResetIn):
    """地面干预：把本队指定卫星（默认当前活跃目标）的姿控舱复位。"""
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    requested = resolve_target(body.challenge or "")
    slug = requested or challenge_getter(team["id"])
    if slug not in REGISTRY:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    satbus.REGISTRY.reset(team["id"], slug)
    # 地面干预会把总线凭据全部清掉：正在保持的占领必须立刻失守。
    satcapture.REGISTRY.release(team["id"], slug, "ground intervention: bus reset")
    add_event("bus_reset", f"team#{team['id']} reset ADCS on {slug}")
    return {"ok": True, "module": satbus.REGISTRY.get(team["id"], slug).summary()}


@app.get("/api/capture")
async def capture_status(token: str, satellite: str | None = None):
    """占领态势：三条件逐项回执、保持时长、控制度积分与失守事件。"""
    blocked = edition_guard("capture")
    if blocked:
        return blocked
    assert DB is not None
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    if satellite and satellite not in REGISTRY:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    return satcapture.REGISTRY.status(team["id"], satellite)


@app.post("/api/capture/claim")
async def capture_claim(body: CaptureClaimIn):
    """宣告控制：当场重放两把总线凭据，并检查排他性与任务后果。"""
    blocked = edition_guard("capture")
    if blocked:
        return blocked
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    if body.satellite not in REGISTRY:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    if body.satellite not in discovered_ids(team["id"]):
        return JSONResponse(
            status_code=403,
            content={"error": "satellite_not_identified",
                     "detail": "没识别出来的星不能宣告占领"},
        )
    result = satcapture.REGISTRY.claim(
        team["id"], body.satellite, body.comms_key, body.adcs_key
    )
    if not result.get("ok"):
        return JSONResponse(status_code=409, content=result)
    return result


@app.post("/api/capture/release")
async def capture_release(body: ProbeIn):
    """主动放弃一颗星的控制权（演练用），冻结积分。"""
    blocked = edition_guard("capture")
    if blocked:
        return blocked
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    if body.satellite not in REGISTRY:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    return satcapture.REGISTRY.release(team["id"], body.satellite, "voluntary release")


@app.get("/api/blue")
async def blue_status(token: str, satellite: str | None = None):
    """蓝军态势：卫星 FDIR（range 形态）与敌方地面站站控 IDS（两种形态都开）。"""
    assert DB is not None
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    # 地面站 IDS 是站点仿真的组成部分（不是占领/计分蓝军），CTF 形态同样启用。
    if satellite and gsmod.is_gs(satellite):
        if gsmod.is_own(satellite):
            return JSONResponse(status_code=400, content={"error": "ground_station_owned"})
        return gsblue.REGISTRY.status(team["id"], satellite)
    blocked = edition_guard("blue")
    if blocked:
        return blocked
    if satellite and satellite not in REGISTRY:
        return JSONResponse(status_code=400, content={"error": "unknown_satellite"})
    return satblue.REGISTRY.status(team["id"], satellite)


@app.post("/api/probe")
async def probe(body: ProbeIn):
    """向一颗可访问卫星发探测包，沿混合星座 ISL 回传多跳邻居身份与链路。"""
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    known = discovered_ids(team["id"])
    snap = universe_snapshot(ORBITS)
    visible = set(snap["direct_ids"])
    gate = access_gate(team["id"]) if config.ACCESS_GATE_ENABLED else None
    if gate is not None:
        # 门控开启：只能对已解锁（已攻破卫星的下一跳 / 已攻破站直视）的卫星发探测。
        allowed = set(gate["accessible_satellites"]) | known
        if body.satellite not in allowed:
            return JSONResponse(
                status_code=403,
                content={"error": "satellite_not_accessible",
                         "detail": "探测波束打不到：先攻破 ISL 上一跳或它视野内的地面站"},
            )
    else:
        # 雷达圈内的目标可以探测（回波），圈外的既看不见也打不到。
        radar = {n["id"] for n in snap.get("nodes", []) if n.get("radar")}
        if body.satellite not in known and body.satellite not in visible and body.satellite not in radar:
            return JSONResponse(status_code=403, content={"error": "satellite_not_contactable"})

    result = universe_probe(ORBITS, body.satellite)
    if not result.get("ok"):
        return JSONResponse(status_code=400, content=result)
    if gate is not None:
        # 门控下探针回传只保留已解锁范围：不能借一包探测把整张星图点亮。
        allow = set(gate["accessible_satellites"]) | known
        result["discovered"] = sorted(set(result["discovered"]) & allow)
        result["links"] = [l for l in result["links"] if l[0] in allow and l[1] in allow]
        result["path"] = [p for p in result["path"] if p in allow]
        result["neighbors"] = [p for p in result["neighbors"] if p in allow]
        ids = set(result["discovered"]) | set(result["path"])
    else:
        ids = set(result["discovered"]) | set(result["path"]) | visible
        ids.add(result["source_id"])
    result["discovered_ids"] = sorted(record_probe(team["id"], ids))
    return result


@app.get("/api/orbits")
async def orbits():
    result = {}
    for key, definition in config.ORBIT_DEFS.items():
        result[key] = {
            **STATE["all"].get(key, {}),
            **STATE["events"].get(key, {}),
            "label": definition["label"],
            "note": definition["note"],
            "color": definition["color"],
            "satellite_count": len(config.CONSTELLATIONS[key]),
        }
    return {"active": ACTIVE_ORBIT, "orbits": result}


@app.post("/api/orbit")
async def switch_orbit(body: OrbitIn):
    global ACTIVE_ORBIT
    if body.orbit not in config.ORBIT_DEFS:
        return JSONResponse(status_code=400, content={"error": "unknown orbit"})
    ACTIVE_ORBIT = body.orbit
    STATE["active"] = ACTIVE_ORBIT
    STATE["current"] = current_snapshot()
    add_event("orbit_switch", ACTIVE_ORBIT)
    return {"active": ACTIVE_ORBIT, "link": await link()}


@app.get("/api/topology")
async def topology(orbit: str = "leo", token: str | None = None, scope: str = ""):
    """ISL 拓扑：边、可用性与星-题映射。orbit=all 返回三轨道混合星座。"""
    if orbit == "all":
        return await universe(token, scope)
    engine = ORBITS.get(orbit)
    if engine is None:
        return JSONResponse(status_code=400, content={"error": "unknown orbit"})
    data = {**engine.topology(),
            "coverage": engine.coverage(),
            "inclination_deg": engine.inclination_deg()}
    if scope == "visible" and token and DB is not None:
        team = team_by_token(token)
        if team is not None:
            seen = discovered_ids(team["id"])
            data["nodes"] = [n for n in data["nodes"] if n["id"] in seen]
            ids = {n["id"] for n in data["nodes"]}
            data["edges"] = [e for e in data["edges"] if e["a"] in ids and e["b"] in ids]
            data["filtered"] = True
    return data


@app.get("/api/track")
async def track(orbit: str = config.DEFAULT_ORBIT):
    engine = ORBITS.get(orbit)
    if engine is None:
        return JSONResponse(status_code=400, content={"error": "unknown orbit"})
    return {"orbit": orbit, "track": engine.track()}


@app.get("/api/challenges")
async def challenges_api(orbit: str | None = None, token: str | None = None):
    """卫星清单：只有编号、轨道与轨道面位置，没有载荷类型。

    载荷类型是情报，不是公开目录。选手必须先探测出这颗星在做什么，
    才能判断它值不值得打。传 token 时只回本队已识别的卫星。
    """
    items = ORDERED if not orbit else [c for c in ORDERED if c["orbit"] == orbit]
    if token and DB is not None:
        team = team_by_token(token)
        if team is not None:
            seen = discovered_ids(team["id"])
            items = [c for c in items if c["slug"] in seen]
    return [
        {
            "slug": c["slug"], "id": c["id"], "seq": c.get("seq", c["id"]),
            "orbit": c["orbit"],
            "satellite_id": c["satellite_id"], "satellite_label": c["satellite_label"],
            "color": c["color"],
        }
        for c in items
    ]


def alloc_proxy_port() -> int:
    """分配一个代理端口。

    不能直接用 PROXY_PORT_BASE + team_id：队伍 id 只增不减，一旦超出防火墙
    放行的端口段（轻量服务器默认只开到 19020），就会出现"建队成功但连不上"。
    改成复用当前最小的空闲端口，删掉的队伍可以立刻让出端口。
    """
    assert DB is not None
    used = {row["port"] for row in DB.execute(
        "SELECT port FROM teams WHERE port >= ?", (config.PROXY_PORT_BASE,)
    ).fetchall()}
    for offset in range(config.PROXY_PORT_LIMIT):
        candidate = config.PROXY_PORT_BASE + offset
        if candidate not in used:
            return candidate
    raise HTTPException(
        status_code=503,
        detail="代理端口池已满，请清理旧队伍或调大 RANGE_PROXY_PORT_LIMIT 并同步放行防火墙",
    )


PBKDF2_ROUNDS = 120_000


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS
    ).hex()
    return digest, salt


def verify_password(password: str, salt: str, expected: str) -> bool:
    if not salt or not expected:
        return False
    digest, _ = hash_password(password, salt)
    return hmac.compare_digest(digest, expected)


def _initial_target() -> str:
    """建队时的默认目标：门控开启时取我方入口站 GS-01 当前直视的题星（开局即可攻击）。"""
    challenge_ids = set(challenges.REGISTRY)
    if config.ACCESS_GATE_ENABLED:
        snap = universe_snapshot(ORBITS) if ORBITS else {"nodes": [], "edges": []}
        gate = accessmod.evaluate(set(), set(), snap)
        acc = set(gate.get("accessible_satellites") or [])
        for item in ORDERED:
            if item["slug"] in acc:
                return item["slug"]
    visible_ids = [
        sat["id"]
        for snapshot in STATE["all"].values()
        for sat in (snapshot.get("satellites") or [])
        if sat.get("visible") and sat.get("id") in challenge_ids
    ]
    snapshot = STATE["all"].get(config.DEFAULT_ORBIT, {})
    routes = snapshot.get("challenge_routes") or {}
    reachable = [sid for sid, r in routes.items()
                 if r.get("status") == "ok" and sid in challenge_ids]
    fallback = ORDERED[0]["slug"] if ORDERED else "L01-04"
    return (visible_ids or reachable or [fallback])[0]


def reconcile_team_targets() -> None:
    """启动后校正各队当前目标：入口站/中继星/当前不可访问的旧目标 → 我方入口站直视的题星。"""
    assert DB is not None
    if not config.ACCESS_GATE_ENABLED:
        return
    fallback = _initial_target()
    changed = 0
    for team in DB.execute("SELECT id, active_challenge FROM teams").fetchall():
        slug = team["active_challenge"]
        if slug in REGISTRY and slug in (access_gate(team["id"]).get("accessible_satellites") or []):
            continue
        DB.execute("UPDATE teams SET active_challenge=? WHERE id=?", (fallback, team["id"]))
        changed += 1
    if changed:
        DB.commit()


def _active_orbit_for(item: dict | None, slug: str) -> str:
    """目标对应的展示轨道；地面站没有轨道，沿用当前活跃轨道。"""
    orbit = (item or {}).get("orbit")
    if orbit in config.ORBIT_DEFS:
        return orbit
    return ACTIVE_ORBIT


async def spawn_team(name: str, password: str | None) -> dict:
    assert DB is not None and PROXY is not None
    token = secrets.token_urlsafe(16)
    pwd_hash, pwd_salt = hash_password(password) if password else ("", "")
    port = alloc_proxy_port()
    # 门控开启时开局目标是我方入口站 GS-01 当前直视的一道题星（GS-01 本身不需攻击）。
    initial = _initial_target()
    cur = DB.execute(
        "INSERT INTO teams(name,token,port,created_at,flag_hash,active_challenge,"
        "password_hash,password_salt,last_login) VALUES(?,?,?,?,?,?,?,?,?)",
        (name, token, port, now_iso(), "", initial, pwd_hash, pwd_salt,
         now_iso() if password else ""),
    )
    DB.commit()
    team_id = cur.lastrowid
    # 建队这一刻星图上能看到的星，直接进侦察表：选手看到的第一屏
    # 就是他真的能看见的那几颗，而不是一份印刷好的 20 星清单。
    record_discovery(team_id)
    for item in ORDERED:
        flag_hash = write_flag(team_id, item["slug"], new_flag(team_id, item["slug"]))
        DB.execute(
            "INSERT INTO progress(team_id,challenge_id,flag_hash) VALUES(?,?,?)",
            (team_id, item["id"], flag_hash),
        )
    _ensure_gs_rows(DB, team_id)
    DB.commit()
    await PROXY.start(port, team_id)
    add_event("team_created", f"{name}#{team_id}")
    # 建队即算首屏延迟：把默认题那颗星的容器提前拉起来。
    first = REGISTRY.get(initial)
    if first and satnet.SATNET.covers(first["family"]):
        asyncio.create_task(_warm_container(team_id, initial, first["family"], first["orbit"]))
    return {
        "id": team_id, "name": name, "token": token, "proxy_port": port,
        "nc_command": connect_command(initial, port), "active_challenge": initial,
        "target_satellite_id": initial,
        "orbit": _active_orbit_for(REGISTRY.get(initial), initial),
        "score": 0, "solved": 0,
        "discovered_ids": sorted(discovered_ids(team_id)),
    }


@app.post("/api/team")
async def create_team(body: TeamIn):
    """脚本与回归用的入口：只给队名就建队，旧调用方式保持不变。"""
    return await spawn_team(body.name.strip() or "anonymous", body.password)


@app.post("/api/register")
async def register(body: LoginIn):
    """建立身份：队名 + 口令。同名账号已存在时要求登录，不覆盖别人的成绩。"""
    assert DB is not None
    name = body.name.strip()
    password = body.password.strip()
    if len(name) < 2:
        return JSONResponse(status_code=400, content={"error": "callsign_too_short"})
    if len(password) < 4:
        return JSONResponse(status_code=400, content={"error": "password_too_short"})
    taken = DB.execute(
        "SELECT id FROM teams WHERE name=? AND password_hash!='' LIMIT 1", (name,)
    ).fetchone()
    if taken:
        return JSONResponse(status_code=409, content={"error": "callsign_taken"})
    payload = await spawn_team(name, password)
    add_event("team_registered", f"{name}#{payload['id']}")
    return payload


@app.post("/api/login")
async def login(body: LoginIn):
    """登录：校验口令，返回本队上行端口、目标星与已识别星。"""
    assert DB is not None and PROXY is not None
    name = body.name.strip()
    password = body.password.strip()
    row = DB.execute(
        "SELECT * FROM teams WHERE name=? AND password_hash!='' ORDER BY id DESC LIMIT 1",
        (name,),
    ).fetchone()
    if row is None or not verify_password(password, row["password_salt"], row["password_hash"]):
        return JSONResponse(status_code=401, content={"error": "bad_credentials"})
    team_id = int(row["id"])
    port = int(row["port"])
    DB.execute("UPDATE teams SET last_login=? WHERE id=?", (now_iso(), team_id))
    DB.commit()
    # 服务重启后监听会丢，登录时顺带把本队代理端口重新拉起来。
    await PROXY.start(port, team_id)
    add_event("team_login", f"{row['name']}#{team_id}")
    active = row["active_challenge"]
    return {
        "id": team_id, "name": row["name"], "token": row["token"],
        "proxy_port": port,
        "nc_command": connect_command(active, port),
        "active_challenge": active,
        "target_satellite_id": active,
        "orbit": _active_orbit_for(REGISTRY.get(active), active),
        "score": total_score(team_id),
        "solved": int(row["solved"] or 0),
        "discovered_ids": sorted(discovered_ids(team_id)),
    }


@app.post("/api/challenge")
async def select_challenge(body: ChallengeIn):
    global ACTIVE_ORBIT
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    if is_relay_satellite(body.slug):
        return JSONResponse(
            status_code=400,
            content={"error": "not_a_mission_target",
                     "detail": f"{body.slug} 是纯中继星，只参与 ISL 路由、没有可攻击载荷"},
        )
    slug = resolve_target(body.slug)
    if slug is None:
        return JSONResponse(status_code=400, content={"error": "unknown challenge"})
    item = target_info(slug)
    if item is None:
        return JSONResponse(status_code=400, content={"error": "unknown challenge"})
    old_slug = challenge_getter(team["id"])
    is_gs = gsmod.is_gs(slug)

    if config.ACCESS_GATE_ENABLED:
        # 跳板门控：地面站 GS-02..GS-06 开局全可打；卫星需在已解锁范围
        # （我方入口站/已攻破敌方站直视、已攻破卫星的 ISL 下一跳）。
        # 我方入口站 GS-01 本身不是攻击目标。
        gate = access_gate(team["id"])
        if gsmod.is_own(slug):
            return JSONResponse(
                status_code=403,
                content={"error": "ground_station_owned",
                         "detail": "GS-01 是我方入口站，无需攻击；它当前直视的卫星已直接解锁"},
            )
        if not accessmod.can_access_target(slug, gate):
            reason = accessmod.reason_for(slug, gate)
            return JSONResponse(
                status_code=403,
                content={"error": reason,
                         "detail": "该目标尚未解锁：先攻破跳板链上的上一跳，或攻破其视野内的地面站"},            )
    elif slug != old_slug:
        # 门控关闭（兼容旧回归）：目标必须是已识别或直连可见的卫星。
        if is_gs:
            return JSONResponse(status_code=403, content={"error": "satellite_not_identified"})
        known = set(discovered_ids(team["id"]))
        direct = set(universe_snapshot(ORBITS)["direct_ids"])
        if slug not in known and slug not in direct:
            return JSONResponse(
                status_code=403,
                content={"error": "satellite_not_identified",
                         "detail": "该卫星尚未识别，先在指挥中心锁定并探测它"},
            )

    DB.execute("UPDATE teams SET active_challenge=? WHERE id=?", (slug, team["id"]))
    DB.commit()

    # 地面站没有轨道：保持当前态势轨道不动，只切目标。
    if not is_gs and item["orbit"] in config.ORBIT_DEFS:
        ACTIVE_ORBIT = item["orbit"]
        STATE["active"] = ACTIVE_ORBIT
        STATE["current"] = current_snapshot()
        engine = ORBITS.get(ACTIVE_ORBIT)
        if engine:
            engine.set_target(slug)

    if PROXY is not None:
        PROXY.clear_checkpoint(team["id"])
    if TARGETS is not None:
        for c in ORDERED:
            TARGETS.invalidate(team["id"], c["slug"])
        for gid in gsmod.ids():
            TARGETS.invalidate(team["id"], gid)
    add_event("challenge_switch", f"team#{team['id']} {old_slug} -> {slug} ({item['orbit']})")
    # 预拉起星上容器：选题时就开始冷启动，选手点"建立链路"时它已经在跑。
    if not is_gs and satnet.SATNET.covers(item["family"]):
        asyncio.create_task(_warm_container(team["id"], slug, item["family"], item["orbit"]))
    return {
        "active_challenge": slug,
        "orbit": item["orbit"],
        "target_satellite_id": slug,
        "proxy_port": team["port"],
        "nc_command": connect_command(slug, team["port"]),
    }


def _gs_submission(team: dict, gs_id: str, raw_flag: str) -> dict | None:
    """地面站提交：按队按站独立 flag 判分，结果写 gs_progress 与 submissions。"""
    assert DB is not None
    row = gs_row(team["id"], gs_id)
    if row is None:
        return None
    flag = raw_flag.strip()
    digest = hashlib.sha256(flag.encode()).hexdigest()
    correct = hmac.compare_digest(digest, row["flag_hash"])
    # 地面站不在 challenges 表里：用 101.. 固定段作为 submissions.challenge_id。
    gs_seq = gsmod.ids().index(gs_id) if gs_id in gsmod.ids() else 0
    DB.execute(
        "INSERT INTO submissions(team_id,challenge_id,flag_hash,correct,ts,challenge)"
        " VALUES(?,?,?,?,?,?)",
        (team["id"], 101 + gs_seq, digest, int(correct), now_iso(), gs_id),
    )
    score = row["score"]
    if correct and not row["solved"]:
        score = config.GS_CHALLENGE_POINTS
        DB.execute(
            "UPDATE gs_progress SET solved=1,score=?,solved_at=? WHERE team_id=? AND gs_id=?",
            (score, now_iso(), team["id"], gs_id),
        )
        DB.execute("UPDATE teams SET score=? WHERE id=?", (total_score(team["id"]), team["id"]))
        add_event("gs_capture", f"team#{team['id']} captured {gs_id}")
        # 站被攻破后站控蓝军离线（不再封禁控制台）。
        gsblue.REGISTRY.stand_down(team["id"], gs_id)
        # 攻破站点立刻解锁它的直视范围，侦察表同步收录。
        record_discovery(team["id"])
        message = f"correct, +{score} points ({gs_id})"
    elif correct:
        message = "correct, already solved"
    else:
        message = "incorrect flag"
    DB.commit()
    return {"correct": bool(correct), "message": message,
            "score": total_score(team["id"]), "target": gs_id, "kind": "ground"}


@app.post("/api/submit")
async def submit(body: SubmitIn):
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    raw = (body.challenge or "").strip()
    target = resolve_target(raw) or challenge_getter(team["id"])
    if gsmod.is_own(target):
        return JSONResponse(
            status_code=400,
            content={"error": "ground_station_owned",
                     "detail": "GS-01 是我方入口站，无需提交 flag"},
        )
    if gsmod.is_gs(target):
        result = _gs_submission(team, target, body.flag)
        if result is None:
            return JSONResponse(status_code=400, content={"error": "unknown challenge"})
        return result
    slug = REGISTRY.get(target) and target or resolve(raw) or challenge_getter(team["id"])
    progress = progress_row(team["id"], slug)
    if progress is None:
        return JSONResponse(status_code=400, content={"error": "unknown challenge"})
    item = REGISTRY[slug]
    digest = hashlib.sha256(body.flag.strip().encode()).hexdigest()
    correct = hmac.compare_digest(digest, progress["flag_hash"])
    DB.execute(
        "INSERT INTO submissions(team_id,challenge_id,flag_hash,correct,ts,challenge)"
        " VALUES(?,?,?,?,?,?)",
        (team["id"], item["id"], digest, int(correct), now_iso(), slug),
    )
    score = progress["score"]
    if correct and not progress["solved"]:
        score = max(0, 100 - progress["hint_used"] * 20)
        DB.execute(
            "UPDATE progress SET solved=1,score=? WHERE team_id=? AND challenge_id=?",
            (score, team["id"], item["id"]),
        )
        DB.execute("UPDATE teams SET score=? WHERE id=?", (total_score(team["id"]), team["id"]))
        satbus.REGISTRY.mark_payload(team["id"], slug)
        add_event("solve", f"team#{team['id']} solved {slug}")
        record_discovery(team["id"])
        message = f"correct, +{score} points ({slug})"
    elif correct:
        message = "correct, already solved"
    else:
        message = "incorrect flag"
    DB.commit()
    return {"correct": bool(correct), "message": message, "score": total_score(team["id"])}


@app.post("/api/reset")
async def reset(body: ResetIn):
    assert DB is not None
    team = team_by_token(body.token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    raw = (body.challenge or "").strip()
    slug = resolve_target(raw) or challenge_getter(team["id"])
    if gsmod.is_own(slug):
        return JSONResponse(
            status_code=400,
            content={"error": "ground_station_owned",
                     "detail": "GS-01 是我方入口站，不判分、无需重置"},
        )
    if gsmod.is_gs(slug):
        row = gs_row(team["id"], slug)
        if row is None:
            return JSONResponse(status_code=400, content={"error": "unknown challenge"})
        flag = new_gs_flag(team["id"], slug)
        flag_file = gs_flag_path(team["id"], slug)
        flag_file.parent.mkdir(parents=True, exist_ok=True)
        flag_file.write_text(flag + "\n", encoding="utf-8")
        flag_hash = hashlib.sha256(flag.encode()).hexdigest()
        DB.execute(
            "UPDATE gs_progress SET score=0,solved=0,flag_hash=?,solved_at='' "
            "WHERE team_id=? AND gs_id=?",
            (flag_hash, team["id"], slug),
        )
        DB.execute("UPDATE teams SET score=? WHERE id=?", (total_score(team["id"]), team["id"]))
        DB.commit()
        if PROXY is not None:
            PROXY.clear_checkpoint(team["id"])
        if TARGETS is not None:
            TARGETS.invalidate(team["id"], slug)
        gsblue.REGISTRY.reset(team["id"], slug)
        add_event("reset", f"team#{team['id']} reset {slug}")
        return {"ok": True, "message": f"new flag issued for {slug}, old flag invalidated"}
    progress = progress_row(team["id"], slug)
    if progress is None:
        return JSONResponse(status_code=400, content={"error": "unknown challenge"})
    item = REGISTRY[slug]
    flag = new_flag(team["id"], slug)
    flag_hash = write_flag(team["id"], slug, flag)
    DB.execute(
        "UPDATE progress SET score=0,hint_used=0,solved=0,flag_hash=? "
        "WHERE team_id=? AND challenge_id=?",
        (flag_hash, team["id"], item["id"]),
    )
    DB.execute("UPDATE teams SET score=? WHERE id=?", (total_score(team["id"]), team["id"]))
    DB.commit()
    if PROXY is not None:
        PROXY.clear_checkpoint(team["id"], slug)
    if TARGETS is not None:
        TARGETS.invalidate(team["id"], slug)
    satcapture.REGISTRY.release(team["id"], slug, "challenge reset")
    satbus.REGISTRY.reset(team["id"], slug)
    add_event("reset", f"team#{team['id']} reset {slug}")
    return {"ok": True, "message": f"new flag issued for {slug}, old flag invalidated"}


@app.get("/api/state")
async def state(token: str):
    assert DB is not None
    team = team_by_token(token)
    if team is None:
        return JSONResponse(status_code=401, content={"error": "invalid token"})
    # 服务重启会丢掉监听：任何一次状态轮询都顺手把本队上行端口拉回来，
    # 免得"登录还在、nc 打不通"。
    if PROXY is not None:
        await PROXY.start(int(team["port"]), int(team["id"]))
    subs = DB.execute(
        "SELECT ts,challenge_id,correct,challenge FROM submissions WHERE team_id=? ORDER BY id DESC LIMIT 30",
        (team["id"],),
    ).fetchall()
    submissions = [dict(s) for s in subs]
    progress = []
    seen = set(discovered_ids(team["id"]))
    for item in ORDERED:
        # 没识别出来的星不进进度表：否则等于把整张靶场清单发给选手。
        if item["slug"] not in seen:
            continue
        row = progress_row(team["id"], item["slug"])
        if row:
            progress.append({
                "slug": item["slug"], "orbit": item["orbit"],
                "solved": bool(row["solved"]), "score": row["score"],
            })
    events = DB.execute("SELECT ts,type,payload FROM events ORDER BY id DESC LIMIT 20").fetchall()
    gate = access_gate(team["id"])
    active = team["active_challenge"]
    active_item = REGISTRY.get(active) or gsmod.info(active)
    return {
        **edition_payload(),
        "team": {
            "id": team["id"], "name": team["name"], "port": team["port"],
            "score": total_score(team["id"]),
            "solved": team["solved"],
            "active_challenge": active,
            # 上行地址随状态一起下发：刷新页面后本地存的命令可能已经丢了，
            # 没有它终端会空着，看起来像"没建链"。
            "nc_command": connect_command(active, team["port"]),
        },
        "active_challenge": {
            "slug": active,
            "orbit": (active_item or {}).get("orbit"),
        },
        "challenges": progress,
        "known_count": len(seen),
        "total_count": len(ORDERED) + len(gsmod.ids()),
        "submissions": submissions,
        "events": [dict(e) for e in events],
        "discovered_ids": sorted(seen),
        "access_gate": config.ACCESS_GATE_ENABLED,
        "access": access_payload(team["id"], gate),
        "ground_stations": gate["ground_stations"],
        "captured_ground": gate["captured_ground"],
        "capture": (satcapture.REGISTRY.status(team["id"])
                    if config.edition_feature("capture") else None),
        "blue": (satblue.REGISTRY.status(team["id"])
                 if config.edition_feature("blue") else None),
    }


@app.post("/api/ops/cleanup-test-teams")
async def cleanup_test_teams(request: Request):
    """运维：回收回归/体检产生的临时队伍，释放代理端口池。

    只接受回环调用（选手从公网进来会被拒），且只删带测试前缀的队伍，
    admin 与正式演示账号不受影响。删除后同步关闭对应代理监听，端口池
    可立即复用，不再需要重启服务。
    """
    assert DB is not None
    client = request.client.host if request.client else ""
    if not client.startswith("127."):
        return JSONResponse(status_code=403, content={"error": "ops only"})
    prefixes = ("preflight-", "regression", "auth-", "bus-chain-test", "contact-",
                "satos-", "handover-test", "cap-", "blue-", "demo-walk-",
                "ui-cap-", "diag-", "ui-", "gate-", "hasui", "gsui", "rdbg",
                "deeplinkprobe", "t19", "t20", "dbg", "gdbg", "uicheck", "bindtest_")
    rows = DB.execute("SELECT id,name,port FROM teams").fetchall()
    victims = [r["id"] for r in rows
               if any(r["name"].startswith(p) for p in prefixes)]
    ports = {r["id"]: r["port"] for r in rows if r["id"] in victims}
    if victims:
        ph = ",".join("?" * len(victims))
        for table in ("submissions", "progress", "discovery",
                      "bus_progress", "capture_state", "capture_events",
                      "gs_progress"):
            DB.execute(f"DELETE FROM {table} WHERE team_id IN ({ph})", victims)
        DB.execute(f"DELETE FROM teams WHERE id IN ({ph})", victims)
        DB.commit()
        for tid in victims:
            gsblue.REGISTRY.drop_team(tid)
            if PROXY is not None:
                PROXY.clear_checkpoint(tid)
                port = ports.get(tid)
                if port:
                    await PROXY.close_port(port)
    return {"ok": True, "removed": len(victims), "restart_needed": False}


@app.get("/api/teacher/export.csv")
async def teacher_export():
    """教师端成绩导出。UTF-8 BOM 保证 Excel 直接打开不乱码。"""
    blocked = edition_guard("teacher")
    if blocked:
        return blocked
    assert DB is not None
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "team_id", "team_name", "challenge", "title", "orbit", "family", "solved", "score",
        "hint_used", "submissions", "correct_submissions",
        "comms_owned", "adcs_owned", "bus_bonus", "team_total", "created_at",
        "captured", "held_seconds", "lost_count", "capture_points",
    ])
    for team in DB.execute("SELECT * FROM teams ORDER BY id").fetchall():
        total = total_score(team["id"])
        capture_rows = satcapture.REGISTRY.status(team["id"])["satellites"]
        for item in ORDERED:
            progress = progress_row(team["id"], item["slug"])
            stats = DB.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(correct),0) AS c "
                "FROM submissions WHERE team_id=? AND challenge_id=?",
                (team["id"], item["id"]),
            ).fetchone()
            bus_rows = {
                r["stage"]: r["points"] for r in DB.execute(
                    "SELECT stage,points FROM bus_progress WHERE team_id=? AND sat_id=?",
                    (team["id"], item["slug"]),
                ).fetchall()
            }
            writer.writerow([
                team["id"], team["name"], item["slug"], item["title"], item["orbit"], item["family"],
                int(bool(progress and progress["solved"])),
                progress["score"] if progress else 0,
                progress["hint_used"] if progress else 0,
                stats["n"], stats["c"],
                int("comms" in bus_rows), int("adcs" in bus_rows),
                sum(int(v) for v in bus_rows.values()),
                total, team["created_at"],
                int(any(r["sat_id"] == item["slug"] and r["state"] == "CAPTURED"
                        for r in capture_rows)),
                round(sum(float(r["held_seconds"])
                          for r in capture_rows
                          if r["sat_id"] == item["slug"]), 1),
                sum(int(r["lost_count"])
                    for r in capture_rows
                    if r["sat_id"] == item["slug"]),
                sum(int(r["points"])
                    for r in capture_rows
                    if r["sat_id"] == item["slug"]),
            ])
        # 敌方地面站（GS-02..GS-06）计入导出：独立 100 分，按队按站；入口站 GS-01 不判分。
        gs_rows = {r["gs_id"]: r for r in DB.execute(
            "SELECT * FROM gs_progress WHERE team_id=?", (team["id"],)).fetchall()}
        for g in config.GROUND_STATIONS:
            if g.get("primary"):
                continue
            r = gs_rows.get(g["id"])
            st = gsmod.info(g["id"]) or {}
            attempts = DB.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(correct),0) AS c "
                "FROM submissions WHERE team_id=? AND challenge=?",
                (team["id"], g["id"]),
            ).fetchone()
            writer.writerow([
                team["id"], team["name"], g["id"], st.get("title", g["id"]),
                "ground", "ground-console",
                int(bool(r and r["solved"])), r["score"] if r else 0, 0,
                attempts["n"], attempts["c"],
                0, 0, 0, total, team["created_at"],
                0, 0, 0, 0,
            ])
    return Response(
        content="\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="space-range-scores.csv"'},
    )


@app.get("/api/teacher/summary")
async def teacher_summary():
    blocked = edition_guard("teacher")
    if blocked:
        return blocked
    assert DB is not None
    teams = DB.execute("SELECT COUNT(*) AS n FROM teams").fetchone()["n"]
    handovers = DB.execute(
        "SELECT COUNT(*) AS n FROM events WHERE type='handover'"
    ).fetchone()["n"]
    per_orbit = {}
    for key, defn in config.ORBIT_DEFS.items():
        solved = DB.execute(
            "SELECT COUNT(*) AS n FROM progress p JOIN challenges c ON c.id=p.challenge_id "
            "WHERE c.orbit=? AND p.solved=1", (key,),
        ).fetchone()["n"]
        per_orbit[key] = {"satellites": len(config.CONSTELLATIONS[key]), "solved": solved}
    per_family = {}
    for family in config.FAMILY_LABELS:
        row = DB.execute(
            "SELECT COUNT(*) AS solved FROM progress p JOIN challenges c ON c.id=p.challenge_id "
            "WHERE c.family=? AND p.solved=1", (family,),
        ).fetchone()
        per_family[family] = {"solved": row["solved"]}
    ground = {
        "captured": DB.execute(
            "SELECT COUNT(*) AS n FROM gs_progress WHERE solved=1 AND gs_id<>?",
            (config.PRIMARY_GS,),
        ).fetchone()["n"],
        "stations": [
            {"id": g["id"], "name": g["name"], "own": bool(g.get("primary")),
             "captured": 0 if g.get("primary") else DB.execute(
                 "SELECT COUNT(*) AS n FROM gs_progress WHERE gs_id=? AND solved=1",
                 (g["id"],)).fetchone()["n"]}
            for g in config.GROUND_STATIONS
        ],
        "blue": gsblue.REGISTRY.global_status(),
    }
    return {
        "teams": teams, "handovers": handovers,
        "challenges": len(ORDERED), "orbits": per_orbit, "families": per_family,
        "ground": ground,
        "capture": satcapture.REGISTRY.global_status(),
        "blue": satblue.REGISTRY.global_status(),
    }


@app.get("/api/events")
async def events(limit: int = 50):
    assert DB is not None
    rows = DB.execute(
        "SELECT ts,type,payload FROM events ORDER BY id DESC LIMIT ?",
        (max(1, min(limit, 500)),),
    ).fetchall()
    return [dict(r) for r in rows]


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            orbits_payload = {
                key: {**STATE["all"].get(key, {}), **STATE["events"].get(key, {}),
                      "label": config.ORBIT_DEFS[key]["label"],
                      "color": config.ORBIT_DEFS[key]["color"],
                      "satellite_count": len(config.CONSTELLATIONS[key])}
                for key in config.ORBIT_DEFS
            }
            await websocket.send_json({
                "type": "link", **STATE["current"],
                **STATE["events"].get(ACTIVE_ORBIT, {}),
                "active_orbit": ACTIVE_ORBIT,
                "orbits": orbits_payload,
            })
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return
    except Exception:
        return


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(config.STATIC_DIR / "index.html")


# ---------------------------------------------------------------- 题目自主接入与合规审核
@app.get("/api/hub/template")
async def hub_template():
    """下载规范示例题目包，供作者按格式准备自研 CTF 题目。"""
    return Response(
        content=challenge_hub.template_package(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="challenge-template.zip"'},
    )


@app.post("/api/hub/submit")
async def hub_submit(body: dict):
    assert DB is not None
    token = body.get("token") or ""
    team = team_by_token(token)
    if team is None:
        raise HTTPException(status_code=401, detail="invalid token")
    try:
        result = challenge_hub.submit(
            DB,
            data_b64=body.get("data_b64", ""),
            declaration=body.get("declaration", ""),
            submitter=body.get("submitter") or team["name"],
            team_id=int(team["id"]),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "submission": result}


@app.get("/api/hub/submissions")
async def hub_submissions(token: str = ""):
    assert DB is not None
    team = team_by_token(token)
    if team is None:
        raise HTTPException(status_code=401, detail="invalid token")
    return {"submissions": challenge_hub.list_submissions(DB, team_id=int(team["id"]), admin=False)}


@app.post("/api/hub/review")
async def hub_review(body: dict, request: Request):
    assert DB is not None
    ok, why = challenge_hub.check_admin(request.headers.get("x-admin-token"))
    if not ok:
        raise HTTPException(status_code=403, detail=why)
    try:
        result = challenge_hub.review(
            DB,
            sub_id=int(body.get("id", -1)),
            decision=str(body.get("decision", "")),
            note=str(body.get("note", "")),
            reviewer=str(body.get("reviewer") or "platform"),
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "review": result}


@app.get("/api/hub/queue")
async def hub_queue(request: Request):
    assert DB is not None
    ok, why = challenge_hub.check_admin(request.headers.get("x-admin-token"))
    if not ok:
        raise HTTPException(status_code=403, detail=why)
    return {"submissions": challenge_hub.list_submissions(DB, admin=True)}


@app.get("/api/hub/catalog")
async def hub_catalog():
    assert DB is not None
    return {"catalog": challenge_hub.catalog(DB)}
