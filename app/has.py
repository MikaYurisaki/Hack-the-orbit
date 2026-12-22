"""Hack-a-Sat 2020 真题靶场：发题 / 附件 / 判分。

官方题容器是 stdin/stdout 服务，缺 ticket-taker（官方不开源）来做
"按队发题 + 动态 flag + 判分"。本模块补上这一层：
  - 每个队伍首次开题分配一个稳定 SEED → 题目（卫星/地面站/时间）由官方源码算出
  - FLAG 由 SEED 经服务端密钥派生，只有服务端和题容器知道
  - nc 连接由 targets/has-2020/antenna/has_bridge.py 路由到官方 challenge.py
  - 选手把 nc 输出里的 flag 拿到本页提交，服务端恒定判分

状态以 TEAM token 为 key 持久化到 data/has_seed_map.json（bridge 同读）：
  - 服务重启后恢复已发题目，选手做到一半不会换 flag
  - seed 由 team_id 派生，同一队重开题仍是同一道题
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from pathlib import Path

from . import config

SEED_MAP_PATH = config.DATA_DIR / "has_seed_map.json"
ATTACH_DIR = config.ROOT / "targets" / "has-2020" / "antenna" / "static"
ATTACH_NAME = "examples.tar.gz"

_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}   # token -> {seed, flag, team_id, solved}


def _flag_for(seed: str) -> str:
    digest = hmac.new(config.FLAG_SECRET.encode(), f"has2020-antenna:{seed}".encode(), hashlib.sha256).hexdigest()
    return f"SATCTF{{{digest[:20]}}}"


def _seed_for(team_id: int) -> str:
    digest = hashlib.sha256(f"has2020-antenna-seed:{team_id}:{config.FLAG_SECRET}".encode()).hexdigest()
    return str(int(digest[:18], 16))


def _persist() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        payload = {
            token: {"seed": st["seed"], "flag": st["flag"], "team_id": st.get("team_id")}
            for token, st in _STATE.items()
        }
    tmp = SEED_MAP_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(SEED_MAP_PATH)


def load() -> None:
    """服务启动时恢复已发题目。"""
    if not SEED_MAP_PATH.exists():
        return
    try:
        data = json.loads(SEED_MAP_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    with _LOCK:
        for token, entry in data.items():
            if not isinstance(entry, dict) or "seed" not in entry or "flag" not in entry:
                continue
            _STATE[token] = {
                "seed": str(entry["seed"]),
                "flag": str(entry["flag"]),
                "team_id": entry.get("team_id"),
                "solved": False,
            }


def issue(team_id: int, token: str) -> dict:
    """开题：分配（或复用）该队 SEED/FLAG，返回连接信息。"""
    with _LOCK:
        st = _STATE.get(token)
        if st is None:
            # 同一 team_id 若已有条目（旧 token）则复用其题，避免换 token 换题
            for old in _STATE.values():
                if old.get("team_id") == team_id:
                    st = old
                    break
            if st is None:
                seed = _seed_for(team_id)
                st = {"seed": seed, "flag": _flag_for(seed),
                      "team_id": team_id, "solved": False}
                _STATE[token] = st
            else:
                _STATE[token] = st
        st["team_id"] = team_id
        seed, flag, solved = st["seed"], st["flag"], bool(st.get("solved"))
    _persist()
    port = int(os.environ.get("RANGE_HAS_BRIDGE_PORT", "17200"))
    host = config.SERVER_PUBLIC_HOST
    return {
        "seed": seed,
        "port": port,
        "connect_command": f"nc {host} {port}",
        "first_line": f"TEAM {token}",
        "attachment": f"/api/has/attachment?token={token}",
        "solved": solved,
        "status": "READY",
    }


def status(team_id: int, token: str = "") -> dict:
    with _LOCK:
        st = _STATE.get(token) if token else None
        if st is None:
            for old in _STATE.values():
                if old.get("team_id") == team_id:
                    st = old
                    break
    if not st:
        return {"opened": False, "solved": False}
    return {"opened": True, "solved": bool(st.get("solved")), "seed": st["seed"]}


def submit(team_id: int, token: str, flag: str) -> dict:
    """判定 flag。正确则标记 solved（幂等）。"""
    with _LOCK:
        st = _STATE.get(token)
        if st is None:
            for old in _STATE.values():
                if old.get("team_id") == team_id:
                    st = old
                    break
        if not st:
            return {"ok": False, "error": "not_opened"}
        correct = hmac.compare_digest(str(flag).strip(), st["flag"])
        if correct:
            st["solved"] = True
        solved = bool(st["solved"])
    if correct:
        _persist()
    return {"ok": correct, "solved": solved}


def attachment_path() -> Path | None:
    p = ATTACH_DIR / ATTACH_NAME
    return p if p.exists() else None
